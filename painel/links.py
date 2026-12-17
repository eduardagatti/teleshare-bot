# painel/links.py
"""Links que nunca morrem: o post usa clickli.pro/slug e, quando o destino cai,
a API do encurtador passa a apontar o mesmo slug para o reserva. Nenhuma mensagem é editada."""
import asyncio
import json
import logging
import re
import socket
from datetime import timedelta
from urllib.parse import quote, urlparse

import aiohttp
from telethon import functions

from painel.banco import agora

logger = logging.getLogger(__name__)

# Só estes erros provam que o link caiu. FloodWait, rede etc. NÃO contam como queda.
MORTE = {
    "UsernameNotOccupiedError", "UsernameInvalidError",
    "InviteHashExpiredError", "InviteHashInvalidError", "InviteHashEmptyError",
}
TELEGRAM = {"t.me", "telegram.me", "telegram.dog", "www.t.me"}
SLUG = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FALHAS_PARA_TROCAR = 2


class ErroClickli(Exception):
    pass


def normalizar(url):
    url = (url or "").strip()
    if re.fullmatch(r"@\w{4,32}", url):
        url = "https://t.me/" + url[1:]
    if url and not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "https://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname or re.search(r"\s", url):
        raise ValueError(f"Link inválido: {url or '(vazio)'}")
    return url


def url_curta(ajustes, slug):
    return f"{ajustes['clickli_url'].rstrip('/')}/{slug}"


async def verificar(client, url):
    """('ok' | 'caiu' | 'incerto', motivo)"""
    p = urlparse(url)
    if p.hostname in TELEGRAM:
        return await _verificar_telegram(client, p.path.strip("/"))
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(url, headers={"User-Agent": "Mozilla/5.0 (TeleShare)"}) as r:
                if r.status in (404, 410, 451):
                    return "caiu", f"A página respondeu {r.status}"
                return ("ok", "") if r.status < 400 else ("incerto", f"A página respondeu {r.status}")
    except aiohttp.ClientConnectorError as e:
        if isinstance(e.os_error, socket.gaierror) and e.os_error.errno == socket.EAI_NONAME:
            return "caiu", "O domínio não existe mais"
        return "incerto", "Não consegui conectar ao site"
    except Exception as e:
        return "incerto", type(e).__name__


async def _verificar_telegram(client, caminho):
    if client is None:
        return "incerto", "A conta está desconectada"
    partes = caminho.split("/")
    try:
        if caminho.startswith("+") or partes[0] == "joinchat":
            codigo = partes[0][1:] if caminho.startswith("+") else partes[-1]
            await client(functions.messages.CheckChatInviteRequest(codigo))
            return "ok", ""
        if partes[0] == "s" and len(partes) > 1:
            partes = partes[1:]
        if partes[0] in ("", "c", "addlist", "addstickers", "share", "proxy", "socks") or not re.fullmatch(r"\w{4,32}", partes[0]):
            return "incerto", "Este tipo de link do Telegram não dá para verificar"
        r = await client(functions.contacts.ResolveUsernameRequest(partes[0]))
        for x in list(r.chats) + list(r.users):
            if getattr(x, "deleted", False):
                return "caiu", "A conta foi apagada"
            if getattr(x, "restricted", False) and any(
                    m.platform == "all" for m in (getattr(x, "restriction_reason", None) or [])):
                return "caiu", "O Telegram bloqueou este canal"
        return "ok", ""
    except Exception as e:
        nome = type(e).__name__
        return ("caiu", f"O link não existe mais ({nome})") if nome in MORTE else ("incerto", nome)


class Clickli:
    """Cliente da API descrita em docs/API_CLICKLI.md."""

    def __init__(self, base, chave):
        p = urlparse(base or "")
        if p.scheme != "https" and p.hostname not in ("127.0.0.1", "localhost"):
            raise ErroClickli("O endereço do encurtador precisa começar com https://")
        if not chave:
            raise ErroClickli("Falta a chave da API do clickli (tela Ajustes)")
        self.base = base.rstrip("/") + "/api/v1/links"
        self.headers = {"Authorization": f"Bearer {chave}", "Accept": "application/json"}

    async def _pedir(self, metodo, caminho="", corpo=None):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=self.headers) as s:
                # Sem seguir redirecionamento: a chave não pode ir parar em outro site.
                async with s.request(metodo, self.base + caminho, json=corpo, allow_redirects=False) as r:
                    bruto = await r.text()
                    status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise ErroClickli(f"Não consegui falar com o clickli ({type(e).__name__})")
        try:
            dados = json.loads(bruto)
        except ValueError:
            dados = None
        if status in (401, 403):
            raise ErroClickli("O clickli recusou a chave da API")
        if status == 404 and caminho and isinstance(dados, dict):
            raise ErroClickli("Este slug não existe no clickli")
        if status == 409:
            raise ErroClickli("Este slug já existe no clickli")
        if status not in (200, 201) or not isinstance(dados, dict):
            raise ErroClickli(f"O clickli não respondeu como API (status {status}). A API já foi criada lá?")
        return dados

    async def testar(self):
        d = await self._pedir("GET")
        if not isinstance(d.get("links"), list):
            raise ErroClickli('A resposta da API não tem a lista "links"')
        return len(d["links"])

    async def ler(self, slug):
        return await self._pedir("GET", "/" + quote(slug, safe=""))

    async def criar(self, slug, url):
        return await self._pedir("POST", "", {"slug": slug, "url": url})

    async def apontar(self, slug, url):
        await self._pedir("PATCH", "/" + quote(slug, safe=""), {"url": url})
        # Só considera trocado depois de reler o destino no clickli.
        if (await self.ler(slug)).get("url") != url:
            raise ErroClickli("O clickli aceitou a troca, mas o destino não mudou")


class MonitorLinks:
    def __init__(self, teleshare, banco, avisar):
        self.ts = teleshare
        self.banco = banco
        self.avisar = avisar
        self.trava = asyncio.Lock()

    async def rodar(self):
        while True:
            try:
                aj = await asyncio.to_thread(self.banco.ajustes)
                limite = agora() - timedelta(minutes=aj["intervalo_links"])
                links = await asyncio.to_thread(self.banco.q, """SELECT id FROM painel_links
                    WHERE verificado_em IS NULL OR verificado_em < %s OR (falhas > 0 AND status='instavel')
                    ORDER BY verificado_em NULLS FIRST""", (limite,))
                for l in links:
                    await self.conferir(l["id"])
                    await asyncio.sleep(3)  # o Telegram limita consultas de @usuário
            except Exception:
                logger.exception("Erro no monitor de links")
            await asyncio.sleep(60)

    def _clickli(self, aj):
        return Clickli(aj["clickli_url"], aj["clickli_chave"])

    async def _gravar(self, link_id, **campos):
        campos["verificado_em"] = agora()
        sets = ", ".join(f"{k}=%s" for k in campos)
        await asyncio.to_thread(self.banco.q, f"UPDATE painel_links SET {sets} WHERE id=%s", (*campos.values(), link_id))

    async def conferir(self, link_id):
        async with self.trava:
            link = await asyncio.to_thread(self.banco.um, "SELECT * FROM painel_links WHERE id=%s", (link_id,))
            if not link:
                return
            aj = await asyncio.to_thread(self.banco.ajustes)
            # Se você mudou o destino direto no clickli, o painel acompanha.
            if aj["clickli_chave"]:
                try:
                    real = (await self._clickli(aj).ler(link["slug"])).get("url")
                    if real and real != link["destino"]:
                        link.update(destino=real, falhas=0)
                        await self._gravar(link_id, destino=real, falhas=0)
                except ErroClickli as e:
                    logger.warning(f"clickli /{link['slug']}: {e}")
            estado, motivo = await verificar(self.ts.clients.get(link["conta"]), link["destino"])
            if estado == "ok":
                await self._gravar(link_id, status="ok", falhas=0, erro=None)
            elif estado == "incerto":
                # Não dá para afirmar nada: mantém o status anterior.
                await self._gravar(link_id, erro=f"Não deu para verificar: {motivo}")
            elif link["falhas"] + 1 < FALHAS_PARA_TROCAR:
                await self._gravar(link_id, status="instavel", falhas=link["falhas"] + 1, erro=motivo)
            else:
                await self._trocar(link, aj, motivo)

    async def _trocar(self, link, aj, motivo):
        conta, curta = link["conta"], url_curta(aj, link["slug"])
        client = self.ts.clients.get(conta)
        reservas, novo = list(link["reservas"]), None
        for r in list(reservas):
            estado, _ = await verificar(client, r)
            if estado == "ok":
                novo = r
                break
            if estado == "caiu":
                reservas.remove(r)
        if not novo:
            await self._gravar(link["id"], status="caiu", falhas=FALHAS_PARA_TROCAR, erro=motivo, reservas=json.dumps(reservas))
            await self.avisar(conta, f"caiu:{link['id']}:{link['destino']}",
                              f"🚨 **{link['nome']}** caiu e não há reserva funcionando.\n{link['destino']}\n\nCadastre um link novo no painel: {curta} volta a funcionar em todos os posts.")
            return
        try:
            await self._clickli(aj).apontar(link["slug"], novo)
        except ErroClickli as e:
            await self._gravar(link["id"], status="caiu", falhas=FALHAS_PARA_TROCAR, erro=f"Tentei trocar e falhou: {e}", reservas=json.dumps(reservas))
            await self.avisar(conta, f"api:{link['id']}", f"🚨 **{link['nome']}** caiu e a troca pelo clickli falhou: {e}")
            return
        reservas.remove(novo)
        await self._registrar(link, novo, reservas, motivo)
        await self.avisar(conta, "", f"🔄 **{link['nome']}** caiu e já foi trocado.\n❌ {link['destino']}\n✅ {novo}\n\n{curta} continua igual em todos os posts. Reservas restantes: {len(reservas)}", sempre=True)

    async def _registrar(self, link, novo, reservas, motivo):
        def f(c):
            c.execute("""UPDATE painel_links SET destino=%s, reservas=%s, status='ok', falhas=0, erro=NULL,
                         verificado_em=now() WHERE id=%s""", (novo, json.dumps(reservas), link["id"]))
            c.execute("INSERT INTO painel_trocas (link_id,antigo,novo,motivo) VALUES (%s,%s,%s,%s)",
                      (link["id"], link["destino"], novo, motivo))
        await asyncio.to_thread(self.banco.transacao, f)

    async def trocar_manual(self, link_id, novo):
        async with self.trava:
            link = await asyncio.to_thread(self.banco.um, "SELECT * FROM painel_links WHERE id=%s", (link_id,))
            aj = await asyncio.to_thread(self.banco.ajustes)
            await self._clickli(aj).apontar(link["slug"], novo)
            await self._registrar(link, novo, [r for r in link["reservas"] if r != novo], "Troca manual")


# ---------- converter agendamentos antigos para o link curto ----------
def _u16(t):
    return len(t.encode("utf-16-le")) // 2


def converter_mensagem(dados, antigo, novo):
    """Troca `antigo` por `novo` em texto, entidades e botões. Devolve (dados, mudou)."""
    dados = json.loads(json.dumps(dados))
    nu = re.sub(r"^https?://", "", antigo).rstrip("/")
    igual = lambda u: re.sub(r"^https?://", "", u or "").rstrip("/") == nu
    # As bordas impedem que t.me/canal altere t.me/canal2 ou t.me/canal/10.
    padrao = re.compile(r"(?<![\w./@-])(?:https?://)?" + re.escape(nu) + r"/?(?![\w/?&=%+#-])")
    texto, ents, mudou = dados.get("text") or "", dados.get("entities") or [], False
    for m in reversed(list(padrao.finditer(texto))):
        ini, tam = _u16(texto[:m.start()]), _u16(m.group(0))
        fim, dif = ini + tam, _u16(novo) - tam
        for e in ents:
            if e["offset"] >= fim:
                e["offset"] += dif
            elif e["offset"] <= ini and e["offset"] + e["length"] >= fim:
                e["length"] += dif
        texto = texto[:m.start()] + novo + texto[m.end():]
        mudou = True
    for e in ents:
        if igual(e.get("url")):
            e["url"], mudou = novo, True
    for b in dados.get("buttons") or []:
        if igual(b.get("url")):
            b["url"], mudou = novo, True
    if mudou:
        dados["text"] = texto
        dados["backups"] = {k: v for k, v in (dados.get("backups") or {}).items() if not igual(k)}
    return dados, mudou
