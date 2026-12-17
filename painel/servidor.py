# painel/servidor.py
"""Servidor do painel. Roda dentro do processo do bot e usa as mesmas contas conectadas."""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from aiohttp import web
from PIL import Image
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.tl.types import Channel, Chat, DocumentAttributeVideo

from painel.banco import FUSO, Banco, agora, horarios_da_fila
from painel.links import SLUG, Clickli, ErroClickli, MonitorLinks, converter_mensagem, normalizar, url_curta
from painel.motor import Avisos, Motor, vagas_do_dia
from utils.filters import validate_phone_number

logger = logging.getLogger(__name__)
WEB = Path(__file__).parent / "web"
COOKIE = "painel"
VALIDADE = 7 * 24 * 3600
MAX_UPLOAD = 200 * 1024 * 1024
rotas = web.RouteTableDef()
CHAVE = web.AppKey("painel", object)


class Erro(Exception):
    """Erro com mensagem para mostrar na tela."""


def ok(dados=None):
    return web.json_response(dados if dados is not None else {"ok": True},
                             dumps=lambda d: json.dumps(d, ensure_ascii=False, default=lambda x: x.isoformat()))


def inteiros(lista, minimo, maximo):
    if not isinstance(lista, list) or not all(type(x) is int and minimo <= x <= maximo for x in lista):
        raise Erro("Valor inválido")
    return sorted(set(lista))


def texto(valor, maximo, nome="Texto", vazio=False):
    v = str(valor or "").strip()
    if (not v and not vazio) or len(v) > maximo:
        raise Erro(f"{nome}: preencha com até {maximo} caracteres")
    return v


def pode_publicar(e):
    if isinstance(e, Chat):
        return not (e.left or e.deactivated)
    if not isinstance(e, Channel) or e.left:
        return False
    if e.creator:
        return True
    if e.broadcast:
        return bool(e.admin_rights and e.admin_rights.post_messages)
    bloqueado = any(getattr(r, "send_messages", False) for r in (e.banned_rights, e.default_banned_rights) if r)
    return bool(e.admin_rights) or not bloqueado


class Painel:
    def __init__(self, teleshare):
        self.ts = teleshare
        self.banco = Banco(teleshare.session_storage.get_connection)
        self.avisar = Avisos(teleshare)
        self.motor = Motor(teleshare, self.banco, self.avisar)
        self.monitor = MonitorLinks(teleshare, self.banco, self.avisar)
        self.senha = os.environ.get("PAINEL_SENHA", "")
        self.chave = hashlib.sha256(b"teleshare-painel:" + self.senha.encode()).digest()
        self.tentativas = []
        self.chats = {}
        self.tarefas = set()
        self.runner = None

    # ---------- ciclo de vida ----------
    async def abrir(self):
        await asyncio.to_thread(self.banco.iniciar)
        if len(self.senha) < 10:
            logger.error("PAINEL DESLIGADO: defina PAINEL_SENHA com pelo menos 10 caracteres.")
            return
        app = web.Application(client_max_size=2 * 1024 * 1024, middlewares=[self._porteiro])
        app[CHAVE] = self
        app.add_routes(rotas)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        # No Heroku a porta vem em PORT; no seu PC, só o próprio computador acessa.
        porta = os.environ.get("PORT")
        await web.TCPSite(self.runner, "0.0.0.0" if porta else "127.0.0.1", int(porta or 8080)).start()
        logger.info(f"Painel aberto na porta {porta or 8080}")

    async def rodar(self):
        for c in (self.motor.rodar(), self.monitor.rodar()):
            self.em_segundo_plano(c)
        await asyncio.Event().wait()

    async def fechar(self):
        for t in list(self.tarefas):
            t.cancel()
        if self.runner:
            await self.runner.cleanup()

    def em_segundo_plano(self, coro):
        t = asyncio.create_task(coro)
        self.tarefas.add(t)
        t.add_done_callback(self.tarefas.discard)

    # ---------- acesso ----------
    def _assinar(self, vence):
        return f"{vence}." + hmac.new(self.chave, str(vence).encode(), hashlib.sha256).hexdigest()

    def _logado(self, req):
        vence, _, _ = req.cookies.get(COOKIE, "").partition(".")
        return vence.isdigit() and int(vence) > time.time() and hmac.compare_digest(
            req.cookies[COOKIE].encode(), self._assinar(int(vence)).encode())

    @web.middleware
    async def _porteiro(self, req, handler):
        try:
            if req.path.startswith("/api/"):
                # Cabeçalho próprio: outro site aberto no navegador não consegue enviá-lo.
                if req.method != "GET" and req.headers.get("X-Painel") != "1":
                    raise web.HTTPForbidden()
                if req.path != "/api/entrar" and not self._logado(req):
                    return web.json_response({"erro": "Entre de novo"}, status=401)
            r = await handler(req)
        except web.HTTPException:
            raise
        except (Erro, ErroClickli, ValueError) as e:
            r = web.json_response({"erro": str(e)}, status=400)
        except Exception as e:
            logger.exception("Erro no painel em %s", req.path)
            r = web.json_response({"erro": f"Algo deu errado: {type(e).__name__}"}, status=500)
        r.headers["Cache-Control"] = "no-store"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data: blob:; media-src blob:; style-src 'self' 'unsafe-inline'"
        return r

    # ---------- auxiliares ----------
    async def q(self, *a):
        return await asyncio.to_thread(self.banco.q, *a)

    async def um(self, *a):
        return await asyncio.to_thread(self.banco.um, *a)

    def cliente(self, conta):
        c = self.ts.clients.get(conta)
        if not c:
            raise Erro("Esta conta está desconectada. Conecte em Contas.")
        return c

    async def link_valido(self, conta, link_id):
        if link_id in (None, "", 0):
            return None
        if not await self.um("SELECT 1 FROM painel_links WHERE id=%s AND conta=%s", (int(link_id), conta)):
            raise Erro("Link não encontrado")
        return int(link_id)

    async def backup_repasses(self):
        await asyncio.to_thread(self.ts.session_storage.backup_redirections, self.ts.storage.redirections)


def P(req):
    return req.app[CHAVE]


async def corpo(req):
    try:
        d = await req.json()
    except ValueError:
        raise Erro("Pedido inválido")
    if not isinstance(d, dict):
        raise Erro("Pedido inválido")
    return d


def conta_de(req, d=None):
    c = (d or {}).get("conta") or req.query.get("conta")
    if not c:
        raise Erro("Escolha uma conta")
    return str(c)


# ---------- páginas ----------
@rotas.get("/")
async def inicio(req):
    return web.FileResponse(WEB / "index.html")


@rotas.get("/{arquivo:(app\\.js|estilo\\.css|icone\\.svg|manifest\\.json)}")
async def estatico(req):
    return web.FileResponse(WEB / req.match_info["arquivo"])


# ---------- entrar ----------
@rotas.post("/api/entrar")
async def entrar(req):
    p = P(req)
    p.tentativas = [t for t in p.tentativas if t > time.time() - 300]
    if len(p.tentativas) >= 10:
        raise Erro("Muitas tentativas. Espere 5 minutos.")
    senha = str((await corpo(req)).get("senha") or "")
    if not hmac.compare_digest(senha.encode(), p.senha.encode()):
        p.tentativas.append(time.time())
        await asyncio.sleep(1)
        raise Erro("Senha incorreta")
    r = ok()
    r.set_cookie(COOKIE, p._assinar(int(time.time()) + VALIDADE), max_age=VALIDADE, httponly=True, samesite="Strict",
                 secure=req.headers.get("X-Forwarded-Proto") == "https")
    return r


@rotas.post("/api/sair")
async def sair(req):
    r = ok()
    r.del_cookie(COOKIE)
    return r


# ---------- início ----------
@rotas.get("/api/contas")
async def contas(req):
    p = P(req)
    salvas = {x["phone_number"] for x in await p.q("SELECT phone_number FROM telethon_sessions")}
    return ok([{"conta": c, "ligada": c in p.ts.clients and p.ts.clients[c].is_connected()}
               for c in sorted(salvas | set(p.ts.clients))])


@rotas.get("/api/resumo")
async def resumo(req):
    p, conta = P(req), conta_de(req)
    aj = await asyncio.to_thread(p.banco.ajustes)
    canais = await p.q("SELECT * FROM painel_canais WHERE conta=%s AND ativo", (conta,))
    momento = agora()
    hoje = momento.astimezone(FUSO).date()
    posts = {(x["chat_id"], x["vaga"]): x["status"] for x in await p.q(
        "SELECT chat_id,vaga,status FROM painel_posts WHERE conta=%s AND em > now()-interval '2 days'", (conta,))}
    vagas, proximas = [], []
    for c in canais:
        for dia in (hoje, hoje + timedelta(days=1)):
            for chave, quando in vagas_do_dia(c, dia, aj["variacao_min"]):
                st = posts.get((c["chat_id"], chave))
                if dia == hoje:
                    if not st and quando < momento - timedelta(minutes=30):
                        st = "perdida" if quando >= c["alterado_em"] else None
                        if st is None:
                            continue
                    vagas.append({"titulo": c["titulo"], "chat_id": c["chat_id"], "quando": quando, "status": st or "marcada"})
                if quando > momento and not st:
                    proximas.append({"titulo": c["titulo"], "quando": quando})
    proximas.sort(key=lambda x: x["quando"])
    conta_hoje = await p.um("""SELECT count(*) FILTER (WHERE status='enviado') AS enviados,
        count(*) FILTER (WHERE status<>'enviado' AND status<>'enviando') AS problemas FROM painel_posts
        WHERE conta=%s AND em >= %s""", (conta, momento.astimezone(FUSO).replace(hour=0, minute=0, second=0, microsecond=0)))
    estoque = await asyncio.to_thread(p.banco.copys_restantes, conta, aj["copys_escopo"])
    faltam = []
    if aj["midia_regra"] != "livre":
        cats = [x["categoria"] for x in await p.q(
            "SELECT categoria FROM painel_publicacoes WHERE conta=%s AND ativa AND NOT apagada AND estado='pronta'", (conta,))]
        grupos = {}  # canais que não podem receber a mesma mídia entre si
        for c in canais:
            if c["horarios"] and hoje.weekday() in c["dias"]:
                chaves = ["dia"] if aj["midia_regra"] == "dia" else [f"fila{c['fila_id']}"] if c["fila_id"] else c["horarios"]
                for k in chaves:
                    grupos.setdefault(k, []).append(c["categoria"])
        for cat in [""] + sorted({x for g in grupos.values() for x in g if x}):
            tem = len(cats) if not cat else cats.count(cat)
            precisa = max([len(g) if not cat else g.count(cat) for g in grupos.values()] or [0])
            if 0 < tem < precisa:
                faltam.append({"categoria": cat, "tem": tem, "precisa": precisa})
    tem = await p.um("""SELECT (SELECT count(*) FROM painel_copys WHERE conta=%(c)s AND ativa AND NOT apagada) AS copys,
        (SELECT count(*) FROM painel_publicacoes WHERE conta=%(c)s AND ativa AND NOT apagada) AS midias,
        (SELECT count(*) FROM painel_links WHERE conta=%(c)s) AS links""", {"c": conta})
    return ok({
        "tem": {**tem, "api": bool(aj["clickli_chave"]), "conta": conta in p.ts.clients},
        "faltam_midias": faltam, "midias_acabaram": aj["midias_acabaram"], "midia_regra": aj["midia_regra"],
        "pausado": aj["pausado"], "canais": len(canais), "hoje": conta_hoje, "vagas": vagas, "proximas": proximas[:8],
        "agora": momento, "copys_acabaram": aj["copys_acabaram"], "aviso_estoque": aj["aviso_estoque"],
        "estoque": [{"titulo": c["titulo"], "resta": estoque.get(c["chat_id"], 0), "por_semana": len(c["horarios"]) * len(c["dias"])} for c in canais],
        "links_ruins": await p.q("SELECT nome,status,erro FROM painel_links WHERE conta=%s AND status IN ('caiu','instavel')", (conta,)),
        "canais_erro": await p.q("SELECT titulo,erro FROM painel_canais WHERE conta=%s AND erro IS NOT NULL", (conta,)),
    })


# ---------- canais ----------
@rotas.get("/api/canais")
async def listar_canais(req):
    p, conta = P(req), conta_de(req)
    aj = await asyncio.to_thread(p.banco.ajustes)
    guardados = {c["chat_id"]: c for c in await p.q("SELECT * FROM painel_canais WHERE conta=%s", (conta,))}
    estoque = await asyncio.to_thread(p.banco.copys_restantes, conta, aj["copys_escopo"])
    chats, quando = p.chats.get(conta, ([], 0))
    client = p.ts.clients.get(conta)
    if client and (req.query.get("atualizar") or time.time() - quando > 600):
        chats = []
        async for d in client.iter_dialogs():
            if isinstance(d.entity, (Channel, Chat)):
                chats.append({"chat_id": str(d.id), "titulo": d.name or str(d.id), "pode": pode_publicar(d.entity),
                              "tipo": "canal" if getattr(d.entity, "broadcast", False) else "grupo",
                              "pessoas": getattr(d.entity, "participants_count", None)})
        p.chats[conta] = (chats, time.time())
    vazio = {"ativo": False, "horarios": [], "dias": list(range(7)), "categoria": "", "link_id": None, "erro": None}
    vistos, saida = set(), []
    for c in chats:
        vistos.add(c["chat_id"])
        g = guardados.get(c["chat_id"])
        saida.append({**vazio, **(g or {}), **c, "resta": estoque.get(c["chat_id"]) if g else None})
    for cid, g in guardados.items():
        if cid not in vistos:
            saida.append({**g, "pode": True, "tipo": "canal", "pessoas": None, "resta": estoque.get(cid)})
    return ok(saida)


@rotas.post("/api/canais")
async def salvar_canais(req):
    """Aplica as mesmas mudanças em um ou vários canais."""
    p, d = P(req), await corpo(req)
    conta, m = conta_de(req, d), d.get("mudar") or {}
    alvos = d.get("canais") or []
    if not alvos or len(alvos) > 1000:
        raise Erro("Selecione pelo menos um canal")
    campos = {}
    if "ativo" in m:
        campos["ativo"] = bool(m["ativo"])
    if "horarios" in m:
        campos["horarios"] = inteiros(m["horarios"], 0, 1439)
    if "dias" in m:
        campos["dias"] = inteiros(m["dias"], 0, 6)
    if "categoria" in m:
        campos["categoria"] = texto(m["categoria"], 40, "Categoria", vazio=True)
    if "link_id" in m:
        campos["link_id"] = await p.link_valido(conta, m["link_id"])
    if not campos:
        raise Erro("Nada para mudar")
    if set(campos) & {"ativo", "horarios", "dias"}:
        campos["alterado_em"] = agora()
    if campos.get("ativo"):
        campos["erro"] = None
    nomes = list(campos)

    def f(c):
        if set(campos) & {"horarios", "dias"}:
            # Mudou o horário na mão: o canal sai da fila dele.
            c.execute("SELECT chat_id,horarios,dias FROM painel_canais WHERE conta=%s AND chat_id=ANY(%s) AND fila_id IS NOT NULL",
                      (conta, [str(a["chat_id"]) for a in alvos]))
            saem = [x["chat_id"] for x in c.fetchall()
                    if campos.get("horarios", x["horarios"]) != x["horarios"] or campos.get("dias", x["dias"]) != x["dias"]]
            if saem:
                p.banco.tirar_da_fila(c, conta, saem)
        for a in alvos:
            cid = str(a["chat_id"])
            if not re.fullmatch(r"-?\d{1,20}", cid):
                raise Erro("Canal inválido")
            c.execute(f"""INSERT INTO painel_canais (conta,chat_id,titulo,{','.join(nomes)})
                VALUES (%s,%s,%s,{','.join(['%s'] * len(nomes))})
                ON CONFLICT (conta,chat_id) DO UPDATE SET titulo=EXCLUDED.titulo,{','.join(f'{n}=EXCLUDED.{n}' for n in nomes)}""",
                      (conta, cid, str(a.get("titulo") or cid)[:200], *campos.values()))
    await asyncio.to_thread(p.banco.transacao, f)
    return ok()


@rotas.get("/api/filas")
async def listar_filas(req):
    return ok(await P(req).q("""SELECT f.*, (SELECT bool_or(c.ativo) FROM painel_canais c WHERE c.fila_id=f.id) AS ativa
        FROM painel_filas f WHERE conta=%s ORDER BY inicio, id""", (conta_de(req),)))


@rotas.post("/api/filas")
async def salvar_fila(req):
    p, d = P(req), await corpo(req)
    conta, fid = conta_de(req, d), d.get("id")
    if fid and not await p.um("SELECT 1 FROM painel_filas WHERE id=%s AND conta=%s", (int(fid), conta)):
        raise Erro("Fila não encontrada")
    if fid and d.get("apagar"):  # os canais ficam com os horários que já tinham
        await p.q("DELETE FROM painel_filas WHERE id=%s", (fid,))
        return ok()
    if fid and "ativa" in d:
        await p.q("UPDATE painel_canais SET ativo=%s, alterado_em=now() WHERE fila_id=%s", (bool(d["ativa"]), fid))
        return ok()
    alvos = {str(a["chat_id"]): str(a.get("titulo") or a["chat_id"])[:200] for a in d.get("canais") or []}
    if not 1 <= len(alvos) <= 500 or not all(re.fullmatch(r"-?\d{1,20}", x) for x in alvos):
        raise Erro("Escolha os canais da fila")
    limites = {"inicio": (0, 1439, "Início"), "intervalo": (1, 720, "Intervalo"), "repetir": (0, 1439, "Repetição"), "ate": (0, 1439, "Limite")}
    for k, (a, b, nome) in limites.items():
        if type(d.get(k)) is not int or not a <= d[k] <= b:
            raise Erro(f"{nome}: use um número entre {a} e {b}")
    fila = {"conta": conta, "nome": texto(d.get("nome"), 60, "Nome"), "canais": list(alvos), "dias": inteiros(d.get("dias"), 0, 6),
            **{k: d[k] for k in limites}}
    if not fila["dias"]:
        raise Erro("Escolha pelo menos um dia")
    horarios_da_fila(fila)  # valida antes de gravar

    def f(c):
        cols = list(fila)
        if fid:
            c.execute(f"UPDATE painel_filas SET {','.join(k + '=%s' for k in cols)} WHERE id=%s", (*fila.values(), fid))
            fila["id"] = int(fid)
            c.execute("UPDATE painel_canais SET fila_id=NULL, ativo=FALSE WHERE fila_id=%s AND NOT chat_id = ANY(%s)", (fid, fila["canais"]))
        else:
            c.execute(f"INSERT INTO painel_filas ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) RETURNING id", tuple(fila.values()))
            fila["id"] = c.fetchone()["id"]
        p.banco.tirar_da_fila(c, conta, fila["canais"], menos=fila["id"])
        for cid, titulo in alvos.items():
            # Canal novo na fila entra ligado; os que já estavam mantêm ligado/desligado.
            c.execute("""INSERT INTO painel_canais (conta,chat_id,titulo,ativo) VALUES (%s,%s,%s,TRUE)
                ON CONFLICT (conta,chat_id) DO UPDATE SET titulo=EXCLUDED.titulo,
                  ativo = painel_canais.ativo OR painel_canais.fila_id IS DISTINCT FROM %s""", (conta, cid, titulo, fila["id"]))
        p.banco.aplicar_fila(c, fila)
    await asyncio.to_thread(p.banco.transacao, f)
    return ok()


@rotas.post("/api/publicar-agora")
async def publicar_agora(req):
    p, d = P(req), await corpo(req)
    r = await p.motor.publicar_agora(conta_de(req, d), str(d.get("chat_id")))
    if r["status"] != "enviado":
        raise Erro(r["erro"] or "Não foi enviado")
    return ok()


# ---------- copys ----------
@rotas.get("/api/copys")
async def listar_copys(req):
    return ok(await P(req).q("""SELECT c.id,c.texto,c.categoria,c.ativa, count(p.id) AS usos,
            max(p.em) AS ultimo FROM painel_copys c
        LEFT JOIN painel_posts p ON p.copy_id=c.id AND p.status IN ('enviado','incerto')
        WHERE c.conta=%s AND NOT c.apagada GROUP BY c.id ORDER BY c.id DESC""", (conta_de(req),)))


@rotas.post("/api/copys")
async def importar_copys(req):
    p, d = P(req), await corpo(req)
    lista = d.get("textos")
    if not isinstance(lista, list) or not lista or len(lista) > 2000:
        raise Erro("Cole pelo menos uma copy (máximo de 2000 por vez)")
    lista = [texto(t, 4096, "Cada copy") for t in lista if str(t).strip()]
    return ok(await asyncio.to_thread(p.banco.importar_copys, conta_de(req, d), lista,
                                      texto(d.get("categoria"), 40, "Categoria", vazio=True)))


@rotas.post("/api/copys/mudar")
async def mudar_copys(req):
    from painel.banco import marca_do_texto
    p, d = P(req), await corpo(req)
    conta, ids, m = conta_de(req, d), inteiros(d.get("ids"), 1, 2**31 - 1), d.get("mudar") or {}
    campos = {}
    if "texto" in m:
        if len(ids) != 1:
            raise Erro("Edite uma copy por vez")
        campos["texto"] = texto(m["texto"], 4096, "Copy")
        campos["marca"] = marca_do_texto(campos["texto"])
        if await p.um("SELECT 1 FROM painel_copys WHERE conta=%s AND marca=%s AND id<>%s", (conta, campos["marca"], ids[0])):
            raise Erro("Já existe uma copy igual a esta")
    if "categoria" in m:
        campos["categoria"] = texto(m["categoria"], 40, "Categoria", vazio=True)
    for k in ("ativa", "apagada"):
        if k in m:
            campos[k] = bool(m[k])
    if not campos:
        raise Erro("Nada para mudar")
    await p.q(f"UPDATE painel_copys SET {', '.join(k + '=%s' for k in campos)} WHERE conta=%s AND id = ANY(%s)",
              (*campos.values(), conta, ids))
    return ok()


# ---------- publicações ----------
@rotas.get("/api/publicacoes")
async def listar_publicacoes(req):
    return ok(await P(req).q("""SELECT b.id,b.nome,b.categoria,b.link_id,b.ativa,b.estado,b.erro,
            jsonb_array_length(b.midias) AS midias, b.miniatura IS NOT NULL AS tem_miniatura,
            count(p.id) AS usos, max(p.em) AS ultimo
        FROM painel_publicacoes b LEFT JOIN painel_posts p ON p.publicacao_id=b.id AND p.status IN ('enviado','incerto')
        WHERE b.conta=%s AND NOT b.apagada GROUP BY b.id ORDER BY b.id DESC""", (conta_de(req),)))


@rotas.get("/api/publicacoes/{id:\\d+}/miniatura")
async def miniatura(req):
    r = await P(req).um("SELECT miniatura FROM painel_publicacoes WHERE id=%s", (int(req.match_info["id"]),))
    if not r or not r["miniatura"]:
        raise web.HTTPNotFound()
    return web.Response(body=base64.b64decode(r["miniatura"]), content_type="image/jpeg")


def reduzir(dados):
    """JPEG pequeno em base64, ou None se não for imagem."""
    try:
        im = Image.open(io.BytesIO(dados)).convert("RGB")
        im.thumbnail((320, 320))
        s = io.BytesIO()
        im.save(s, "JPEG", quality=75)
        return base64.b64encode(s.getvalue()).decode()
    except Exception:
        return None


@rotas.post("/api/publicacoes")
async def criar_publicacao(req):
    """Recebe os arquivos e os guarda nas Mensagens Salvas da conta, em segundo plano."""
    p = P(req)
    req._client_max_size = MAX_UPLOAD
    campos, arquivos, mini = {}, [], None
    pasta = tempfile.TemporaryDirectory(prefix="painel_")
    total = 0
    try:
        async for parte in await req.multipart():
            if parte.name == "arquivo":
                if len(arquivos) >= 10:
                    raise Erro("Cada publicação aceita até 10 arquivos")
                nome = re.sub(r"[^\w.-]", "_", os.path.basename(parte.filename or "arquivo"))[-80:]
                destino = Path(pasta.name) / f"{len(arquivos)}_{nome}"
                with open(destino, "wb") as f:
                    while bloco := await parte.read_chunk(256 * 1024):
                        total += len(bloco)
                        if total > MAX_UPLOAD:
                            raise Erro("Passou de 200 MB. Mande o arquivo para as Mensagens Salvas no Telegram e importe de lá.")
                        f.write(bloco)
                arquivos.append(destino)
            elif parte.name == "miniatura":
                mini = reduzir(bytes(await parte.read()))
            else:
                campos[parte.name] = await parte.text()
        conta = conta_de(req, campos)
        client = p.cliente(conta)
        if not arquivos:
            raise Erro("Escolha pelo menos uma foto ou vídeo")
        medidas = json.loads(campos.get("medidas") or "[]")
        linha = await p.um("""INSERT INTO painel_publicacoes (conta,nome,miniatura,categoria,link_id,estado)
            VALUES (%s,%s,%s,%s,%s,'enviando') RETURNING id""",
                           (conta, texto(campos.get("nome"), 120, "Nome"), mini,
                            texto(campos.get("categoria"), 40, "Categoria", vazio=True),
                            await p.link_valido(conta, campos.get("link_id"))))
    except BaseException:
        pasta.cleanup()
        raise

    async def subir():
        try:
            midias = []
            for i, a in enumerate(arquivos):
                med = medidas[i] if i < len(medidas) and isinstance(medidas[i], dict) else {}
                atributos = None
                if med.get("w") and med.get("h"):
                    atributos = [DocumentAttributeVideo(duration=int(med.get("s") or 0), w=int(med["w"]), h=int(med["h"]), supports_streaming=True)]
                m = await client.send_file("me", str(a), caption=f"TeleShare: mídia da publicação {linha['id']}. Não apague.",
                                           supports_streaming=True, attributes=atributos, parse_mode=None)
                midias.append({"id": m.id})
            await p.q("UPDATE painel_publicacoes SET midias=%s, estado='pronta' WHERE id=%s", (json.dumps(midias), linha["id"]))
        except Exception as e:
            logger.exception("Falha ao guardar mídia")
            await p.q("UPDATE painel_publicacoes SET estado='erro', erro=%s WHERE id=%s", (f"{type(e).__name__}: {e}"[:300], linha["id"]))
        finally:
            pasta.cleanup()
    p.em_segundo_plano(subir())
    return ok({"id": linha["id"]})


@rotas.post("/api/publicacoes/mudar")
async def mudar_publicacoes(req):
    p, d = P(req), await corpo(req)
    conta, ids, m = conta_de(req, d), inteiros(d.get("ids"), 1, 2**31 - 1), d.get("mudar") or {}
    campos = {k: bool(m[k]) for k in ("ativa", "apagada") if k in m}
    if "nome" in m:
        campos["nome"] = texto(m["nome"], 120, "Nome")
    if "categoria" in m:
        campos["categoria"] = texto(m["categoria"], 40, "Categoria", vazio=True)
    if "link_id" in m:
        campos["link_id"] = await p.link_valido(conta, m["link_id"])
    if not campos:
        raise Erro("Nada para mudar")
    await p.q(f"UPDATE painel_publicacoes SET {', '.join(k + '=%s' for k in campos)} WHERE conta=%s AND id = ANY(%s)",
              (*campos.values(), conta, ids))
    return ok()


@rotas.get("/api/salvas")
async def listar_salvas(req):
    """Últimas mídias das Mensagens Salvas, com álbuns agrupados."""
    client = P(req).cliente(conta_de(req))
    grupos = {}
    async for m in client.iter_messages("me", limit=150):
        if not (m.photo or m.video or m.gif) or (m.raw_text or "").startswith("TeleShare: mídia"):
            continue
        g = grupos.setdefault(m.grouped_id or f"m{m.id}", {"ids": [], "texto": "", "em": m.date, "tipo": ""})
        g["ids"].insert(0, m.id)
        g["texto"] = g["texto"] or (m.raw_text or "")[:140]
        g["tipo"] = "álbum" if len(g["ids"]) > 1 else "foto" if m.photo else "vídeo"
    return ok(list(grupos.values())[:40])


async def _mini_salva(client, msg_id):
    m = await client.get_messages("me", ids=msg_id)
    if not m or not m.media:
        return None
    return reduzir(await client.download_media(m, bytes, thumb=-1) or b"")


@rotas.get("/api/salvas/{id:\\d+}/miniatura")
async def miniatura_salva(req):
    r = await _mini_salva(P(req).cliente(conta_de(req)), int(req.match_info["id"]))
    if not r:
        raise web.HTTPNotFound()
    return web.Response(body=base64.b64decode(r), content_type="image/jpeg")


@rotas.post("/api/salvas/importar")
async def importar_salvas(req):
    p, d = P(req), await corpo(req)
    conta, ids = conta_de(req, d), inteiros(d.get("ids"), 1, 2**31 - 1)
    if not 1 <= len(ids) <= 10:
        raise Erro("Escolha uma mídia")
    client = p.cliente(conta)
    achadas = await client.get_messages("me", ids=ids)
    if not all(m and m.media for m in achadas):
        raise Erro("Esta mensagem não existe mais nas Mensagens Salvas")
    await p.q("""INSERT INTO painel_publicacoes (conta,nome,miniatura,categoria,link_id,midias) VALUES (%s,%s,%s,%s,%s,%s)""",
              (conta, texto(d.get("nome"), 120, "Nome"), await _mini_salva(client, ids[0]),
               texto(d.get("categoria"), 40, "Categoria", vazio=True), await p.link_valido(conta, d.get("link_id")),
               json.dumps([{"id": i} for i in ids])))
    return ok()


# ---------- links ----------
@rotas.get("/api/links")
async def listar_links(req):
    p, conta = P(req), conta_de(req)
    aj = await asyncio.to_thread(p.banco.ajustes)
    links = await p.q("SELECT * FROM painel_links WHERE conta=%s ORDER BY padrao DESC, nome", (conta,))
    trocas = await p.q("""SELECT t.*, l.nome FROM painel_trocas t JOIN painel_links l ON l.id=t.link_id
                          WHERE l.conta=%s ORDER BY t.id DESC LIMIT 20""", (conta,))
    return ok({"links": [{**l, "curto": url_curta(aj, l["slug"])} for l in links], "trocas": trocas,
               "api": bool(aj["clickli_chave"])})


def reservas_de(d):
    return list(dict.fromkeys(normalizar(r) for r in (d.get("reservas") or []) if str(r).strip()))[:50]


async def _padrao(p, conta, link_id):
    await p.q("UPDATE painel_links SET padrao = (id=%s) WHERE conta=%s", (link_id, conta))


@rotas.post("/api/links")
async def criar_link(req):
    p, d = P(req), await corpo(req)
    conta, slug = conta_de(req, d), str(d.get("slug") or "").strip().strip("/")
    if not SLUG.match(slug):
        raise Erro("O slug aceita letras, números, - e _")
    nome, reservas = texto(d.get("nome") or slug, 80, "Nome"), reservas_de(d)
    destino = None if d.get("existente") else normalizar(d.get("destino"))
    if await p.um("SELECT 1 FROM painel_links WHERE conta=%s AND slug=%s", (conta, slug)):
        raise Erro("Este slug já está no painel")
    aj = await asyncio.to_thread(p.banco.ajustes)
    cli = Clickli(aj["clickli_url"], aj["clickli_chave"])
    if d.get("existente"):
        destino = normalizar((await cli.ler(slug)).get("url"))
    else:
        await cli.criar(slug, destino)
    primeiro = not await p.um("SELECT 1 FROM painel_links WHERE conta=%s", (conta,))
    l = await p.um("INSERT INTO painel_links (conta,nome,slug,destino,reservas) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                   (conta, nome, slug, destino, json.dumps(reservas)))
    if primeiro or d.get("padrao"):
        await _padrao(p, conta, l["id"])
    return ok(l)


async def link_da_conta(req, d):
    l = await P(req).um("SELECT * FROM painel_links WHERE id=%s AND conta=%s", (int(req.match_info["id"]), conta_de(req, d)))
    if not l:
        raise Erro("Link não encontrado")
    return l


@rotas.post("/api/links/{id:\\d+}")
async def mudar_link(req):
    p, d = P(req), await corpo(req)
    l = await link_da_conta(req, d)
    if d.get("apagar"):  # sai do painel; no clickli continua existindo
        await p.q("DELETE FROM painel_links WHERE id=%s", (l["id"],))
        return ok()
    nome, reservas, destino = texto(d.get("nome"), 80, "Nome"), reservas_de(d), normalizar(d.get("destino"))
    if destino != l["destino"]:
        await p.monitor.trocar_manual(l["id"], destino)
    await p.q("UPDATE painel_links SET nome=%s, reservas=%s WHERE id=%s",
              (nome, json.dumps([r for r in reservas if r != destino]), l["id"]))
    if d.get("padrao"):
        await _padrao(p, l["conta"], l["id"])
    return ok()


@rotas.post("/api/links/{id:\\d+}/verificar")
async def verificar_link(req):
    p, d = P(req), await corpo(req)
    l = await link_da_conta(req, d)
    await p.monitor.conferir(l["id"])
    return ok(await p.um("SELECT status, erro, destino FROM painel_links WHERE id=%s", (l["id"],)))


@rotas.post("/api/links/{id:\\d+}/converter")
async def converter(req):
    """Troca o link antigo pelo curto nos agendamentos já existentes."""
    p, d = P(req), await corpo(req)
    l, ss = await link_da_conta(req, d), p.ts.session_storage
    antigo = normalizar(d.get("antigo") or l["destino"])
    curto = url_curta(await asyncio.to_thread(p.banco.ajustes), l["slug"])
    n = 0
    for m in await asyncio.to_thread(ss.get_scheduled_messages, l["conta"], False):
        dados, mudou = converter_mensagem(m["message_data"], antigo, curto)
        if mudou and await asyncio.to_thread(ss.update_scheduled_message_data, m["id"], dados):
            n += 1
    return ok({"trocados": n})


# ---------- repasses e agendamentos que já existiam ----------
@rotas.get("/api/repasses")
async def listar_repasses(req):
    r = P(req).ts.storage.redirections.get(conta_de(req), {})
    return ok([{"id": k, "fontes": v["sources"], "destinos": v["destinations"], "ativo": v.get("active", True)} for k, v in r.items()])


@rotas.post("/api/repasses")
async def salvar_repasse(req):
    p, d = P(req), await corpo(req)
    conta, rid, st = conta_de(req, d), texto(d.get("id"), 60, "Nome"), p.ts.storage
    existe = st.get_redirection(conta, rid)
    if d.get("apagar"):
        await asyncio.to_thread(p.ts.session_storage.delete_scheduled_messages_by_redirection_id, conta, rid)
        st.remove_redirection(conta, rid)
    elif "ativo" in d:
        st.set_redirection_active(conta, rid, bool(d["ativo"]))
    else:
        listas = [[str(x) for x in d.get(k) or []] for k in ("fontes", "destinos")]
        if not all(l and all(re.fullmatch(r"-?\d{1,20}", x) for x in l) for l in listas):
            raise Erro("Escolha pelo menos uma origem e um destino")
        if set(listas[0]) & set(listas[1]):
            raise Erro("O mesmo canal não pode ser origem e destino")
        if d.get("novo") and existe:
            raise Erro("Já existe um repasse com este nome")
        await asyncio.to_thread(st.update_redirection_channels if existe else st.add_redirection, conta, rid, *listas)
    await p.backup_repasses()
    return ok()


@rotas.get("/api/agendamentos")
async def listar_agendamentos(req):
    p, conta = P(req), conta_de(req)
    saida = []
    for m in await asyncio.to_thread(p.ts.session_storage.get_scheduled_messages, conta, False):
        if m["schedule_type"] == "daily":
            hora = f"Todo dia às {m['daily_time'].strftime('%H:%M')}" if m["daily_time"] else "Sem horário"
        else:
            t = m["schedule_time"]
            hora = (t - timedelta(hours=3)).strftime("%d/%m/%Y às %H:%M") if t else "Sem horário"
        saida.append({"id": m["id"], "repasses": m["redirection_ids"], "quando": hora, "ativo": m["active"],
                      "texto": (m["message_data"].get("text") or "")[:300], "midias": len(m["message_data"].get("media") or [])})
    return ok(saida)


@rotas.post("/api/agendamentos")
async def mudar_agendamentos(req):
    p, d = P(req), await corpo(req)
    ids = inteiros(d.get("ids"), 1, 2**31 - 1)
    if d.get("apagar"):
        await p.q("DELETE FROM scheduled_messages WHERE phone_number=%s AND id = ANY(%s)", (conta_de(req, d), ids))
    else:
        await p.q("UPDATE scheduled_messages SET active=%s WHERE phone_number=%s AND id = ANY(%s)", (bool(d.get("ativo")), conta_de(req, d), ids))
    return ok()


# ---------- histórico ----------
@rotas.get("/api/historico")
async def historico(req):
    cond = " AND p.status <> 'enviado'" if req.query.get("problemas") else ""
    return ok(await P(req).q(f"""SELECT p.*, c.texto AS copy, b.nome AS publicacao FROM painel_posts p
        LEFT JOIN painel_copys c ON c.id=p.copy_id LEFT JOIN painel_publicacoes b ON b.id=p.publicacao_id
        WHERE p.conta=%s{cond} ORDER BY p.id DESC LIMIT 300""", (conta_de(req),)))


# ---------- ajustes ----------
@rotas.get("/api/ajustes")
async def ver_ajustes(req):
    aj = await asyncio.to_thread(P(req).banco.ajustes)
    return ok({**aj, "clickli_chave": "", "tem_chave": bool(aj["clickli_chave"])})


@rotas.post("/api/ajustes")
async def salvar_ajustes(req):
    p, d, n = P(req), await corpo(req), {}
    for k in ("pausado", "previa_link"):
        if k in d:
            n[k] = bool(d[k])
    for k, (a, b) in {"atraso_min": (1, 600), "atraso_max": (1, 600), "variacao_min": (0, 25),
                      "aviso_estoque": (0, 500), "intervalo_links": (3, 1440)}.items():
        if k in d:
            if type(d[k]) is not int or not a <= d[k] <= b:
                raise Erro(f"Use um número entre {a} e {b}")
            n[k] = d[k]
    for k, opcoes in {"copys_acabaram": ("parar", "recomecar"), "copys_escopo": ("canal", "todos"),
                       "midias_acabaram": ("parar", "texto"),
                       "midia_regra": ("rodada", "dia", "livre")}.items():
        if k in d:
            if d[k] not in opcoes:
                raise Erro("Opção inválida")
            n[k] = d[k]
    if "clickli_url" in d:
        n["clickli_url"] = normalizar(d["clickli_url"]).rstrip("/")
    if d.get("clickli_chave"):
        n["clickli_chave"] = texto(d["clickli_chave"], 300, "Chave")
    final = {**await asyncio.to_thread(p.banco.ajustes), **n}
    if final["atraso_min"] > final["atraso_max"]:
        raise Erro("O intervalo mínimo não pode ser maior que o máximo")
    await asyncio.to_thread(p.banco.salvar_ajustes, n)
    return ok()


@rotas.post("/api/clickli/testar")
async def testar_clickli(req):
    aj = await asyncio.to_thread(P(req).banco.ajustes)
    return ok({"links": await Clickli(aj["clickli_url"], aj["clickli_chave"]).testar()})


# ---------- conectar conta ----------
@rotas.post("/api/contas/iniciar")
async def conta_iniciar(req):
    p, d = P(req), await corpo(req)
    fone = validate_phone_number(d.get("telefone"))
    if not fone:
        raise Erro("Número inválido. Use código do país + DDD + número, ex.: 5511999999999")
    r = await p.ts.start_client(fone)
    if r is True:
        return ok({"conta": fone, "conectada": True})
    if isinstance(r, TelegramClient):
        return ok({"conta": fone, "conectada": False})
    raise Erro(f"O Telegram recusou: {r or 'tente de novo'}")


@rotas.post("/api/contas/codigo")
async def conta_codigo(req):
    from handlers.messages import setup_message_handlers
    p, d = P(req), await corpo(req)
    conta = conta_de(req, d)
    client = p.ts.pending_clients.get(conta)
    if not client:
        raise Erro("Peça um código novo")
    try:
        if d.get("senha"):
            await client.sign_in(password=str(d["senha"]))
        else:
            await client.sign_in(conta, re.sub(r"\D", "", str(d.get("codigo"))))
    except SessionPasswordNeededError:
        return ok({"precisa_senha": True})
    except Exception as e:
        raise Erro(f"O Telegram recusou: {e}")
    await asyncio.to_thread(p.ts.session_storage.save_session, conta, client.session.save())
    await setup_message_handlers(client, p.ts.storage, is_bot=False, bot_client=p.ts.bot_client)
    p.ts.clients[conta] = client
    p.ts.pending_clients.pop(conta, None)
    return ok({"conectada": True})
