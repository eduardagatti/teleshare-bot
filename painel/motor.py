# painel/motor.py
"""Publica nos canais marcados, nos horários de cada um, com copy e publicação sorteadas."""
import asyncio
import logging
import random
import time
import uuid
import zlib
from datetime import datetime, timedelta

from telethon.errors import FloodWaitError, MediaCaptionTooLongError
from telethon.errors import (
    ChannelPrivateError, ChatAdminRequiredError, ChatWriteForbiddenError,
    UserBannedInChannelError, UserNotParticipantError,
)

from painel.banco import FUSO, agora
from painel.links import url_curta

logger = logging.getLogger(__name__)

TOLERANCIA = timedelta(minutes=30)  # passou disso, a vaga é perdida (bot ficou fora do ar)
SEM_ACESSO = (ChannelPrivateError, ChatAdminRequiredError, ChatWriteForbiddenError,
              UserBannedInChannelError, UserNotParticipantError)


class MidiaApagada(Exception):
    """A mídia não está mais nas Mensagens Salvas."""


def vagas_do_dia(canal, dia, variacao=0):
    """[(chave, momento)] das publicações do canal naquele dia."""
    if dia.weekday() not in canal["dias"]:
        return []
    saida = []
    for minuto in sorted(set(canal["horarios"])):
        base = datetime(dia.year, dia.month, dia.day, minuto // 60, minuto % 60, tzinfo=FUSO)
        chave = base.strftime("%Y-%m-%d %H:%M")
        # Variação fixa por vaga: o mesmo cálculo dá sempre o mesmo resultado.
        extra = zlib.crc32(f"{canal['chat_id']}{chave}".encode()) % (variacao + 1) if variacao else 0
        saida.append((chave, base + timedelta(minutes=extra)))
    return saida


def vagas_vencidas(canal, momento, variacao=0):
    local = momento.astimezone(FUSO)
    saida = []
    for dia in (local.date() - timedelta(days=1), local.date()):
        for chave, quando in vagas_do_dia(canal, dia, variacao):
            # Horário cadastrado depois de já ter passado não dispara na hora.
            if quando <= local <= quando + TOLERANCIA and quando >= canal["alterado_em"]:
                saida.append((chave, quando))
    return saida


def montar_texto(copy, link):
    if "{link}" in copy:
        return copy.replace("{link}", link or "").strip()
    return f"{copy}\n\n{link}" if link else copy


class Motor:
    def __init__(self, teleshare, banco, avisar):
        self.ts = teleshare
        self.banco = banco
        self.avisar = avisar

    async def rodar(self):
        while True:
            try:
                await self.ciclo()
            except Exception:
                logger.exception("Erro no motor de publicação")
            await asyncio.sleep(20)

    async def ciclo(self):
        aj = await asyncio.to_thread(self.banco.ajustes)
        if aj["pausado"]:
            return
        canais = await asyncio.to_thread(self.banco.q, "SELECT * FROM painel_canais WHERE ativo")
        feitas = {(p["conta"], p["chat_id"], p["vaga"]) for p in await asyncio.to_thread(
            self.banco.q, "SELECT conta,chat_id,vaga FROM painel_posts WHERE em > now() - interval '2 days'")}
        fila = [(quando, random.random(), canal, chave) for canal in canais
                for chave, quando in vagas_vencidas(canal, agora(), aj["variacao_min"])
                if (canal["conta"], canal["chat_id"], chave) not in feitas]
        fila.sort(key=lambda x: x[:2])
        for i, (_, _, canal, chave) in enumerate(fila):
            # Relê antes de cada envio: você pode ter pausado no meio da fila.
            aj = await asyncio.to_thread(self.banco.ajustes)
            atual = await asyncio.to_thread(
                self.banco.um, "SELECT * FROM painel_canais WHERE conta=%s AND chat_id=%s AND ativo",
                (canal["conta"], canal["chat_id"]))
            if aj["pausado"]:
                return
            if not atual:
                continue
            enviou = await self.publicar(atual, chave, aj)
            if enviou and i < len(fila) - 1:
                await asyncio.sleep(random.uniform(aj["atraso_min"], aj["atraso_max"]))

    async def publicar_agora(self, conta, chat_id):
        canal = await asyncio.to_thread(
            self.banco.um, "SELECT * FROM painel_canais WHERE conta=%s AND chat_id=%s", (conta, chat_id))
        if not canal:
            raise ValueError("Canal não encontrado no painel")
        if conta not in self.ts.clients:
            raise ValueError("A conta está desconectada")
        aj = await asyncio.to_thread(self.banco.ajustes)
        vaga = f"manual {uuid.uuid4().hex[:12]}"
        await self.publicar(canal, vaga, aj)
        return await asyncio.to_thread(self.banco.um, "SELECT status, erro FROM painel_posts WHERE vaga=%s", (vaga,))

    async def publicar(self, canal, vaga, aj):
        conta, chat = canal["conta"], canal["chat_id"]
        client = self.ts.clients.get(conta)
        if not client:
            await self.avisar(conta, f"fora:{conta}", f"⚠️ A conta {conta} está desconectada e as publicações não estão saindo.")
            return False
        post = await asyncio.to_thread(self.banco.reservar, canal, vaga, aj)
        if not post:
            return False
        if not post["copy"]:
            linha = await asyncio.to_thread(self.banco.um, "SELECT status, erro FROM painel_posts WHERE id=%s", (post["id"],))
            await self.avisar(conta, f"{linha['status']}:{chat}", f"⚠️ **{canal['titulo']}** não publicou: {linha['erro']}. Adicione mais no painel.")
            return False

        pub = post["publicacao"]
        status, erro, msg_id = "enviado", None, None
        try:
            link = await asyncio.to_thread(self.banco.link_do_post, canal, pub)
            texto = montar_texto(post["copy"]["texto"], url_curta(aj, link["slug"]) if link else "")
            msg_id = await self._enviar(client, int(chat), texto, (pub or {}).get("midias") or [], aj["previa_link"])
            if canal["erro"]:
                await asyncio.to_thread(self.banco.q, "UPDATE painel_canais SET erro=NULL WHERE conta=%s AND chat_id=%s", (conta, chat))
        except MidiaApagada:
            # Nada foi enviado: tira a mídia do rodízio, libera a vaga e publica com outra.
            def trocar(c):
                c.execute("UPDATE painel_publicacoes SET estado='erro', erro='Foi apagada das Mensagens Salvas' WHERE id=%s", (pub["id"],))
                c.execute("DELETE FROM painel_posts WHERE id=%s", (post["id"],))
            await asyncio.to_thread(self.banco.transacao, trocar)
            await self.avisar(conta, f"midia:{pub['id']}", f"⚠️ A mídia **{pub['nome']}** foi apagada das Mensagens Salvas e saiu do rodízio. Suba de novo no painel se quiser usar.")
            return await self.publicar(canal, vaga, aj)
        except SEM_ACESSO as e:
            status, erro = "falhou", f"Sem permissão para publicar ({type(e).__name__})"
            await asyncio.to_thread(self.banco.q, "UPDATE painel_canais SET ativo=FALSE, erro=%s WHERE conta=%s AND chat_id=%s", (erro, conta, chat))
            await self.avisar(conta, f"acesso:{chat}", f"⚠️ **{canal['titulo']}** foi desligado do automático: a conta não consegue mais publicar lá.")
        except (asyncio.TimeoutError, ConnectionError) as e:
            status, erro = "incerto", f"A conexão caiu durante o envio ({type(e).__name__})"
        except FloodWaitError as e:
            status, erro = "falhou", f"O Telegram pediu para esperar {e.seconds}s"
            await self.avisar(conta, f"flood:{conta}", f"⚠️ O Telegram limitou a conta {conta} por {e.seconds}s. Aumente o intervalo entre canais.")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Falha ao publicar em %s", chat)
            status, erro = "falhou", f"{type(e).__name__}: {e}"[:300]
        await asyncio.to_thread(self.banco.finalizar, post["id"], status, erro, msg_id)

        if aj["copys_acabaram"] == "parar":
            resta = (await asyncio.to_thread(self.banco.copys_restantes, conta, aj["copys_escopo"])).get(chat, 0)
            if resta <= aj["aviso_estoque"]:
                await self.avisar(conta, f"estoque:{chat}", f"📉 **{canal['titulo']}**: restam só {resta} copys inéditas.")
        return True

    async def _enviar(self, client, chat, texto, midias, previa):
        try:
            destino = await client.get_input_entity(chat)
        except ValueError:
            await client.get_dialogs()  # a sessão em texto não guarda os canais entre reinícios
            destino = await client.get_input_entity(chat)
        arquivos = []
        if midias:
            msgs = await client.get_messages("me", ids=[int(m["id"]) for m in midias])
            arquivos = [m.media for m in msgs if m and m.media]
            if len(arquivos) != len(midias):
                raise MidiaApagada()

        async def tentar(f):
            try:
                return await f()
            except FloodWaitError as e:
                if e.seconds > 120:
                    raise
                await asyncio.sleep(e.seconds + 1)
                return await f()

        def so_texto():
            return client.send_message(destino, texto, parse_mode="md", link_preview=previa)

        if not arquivos:
            r = await tentar(so_texto)
        else:
            arq = arquivos if len(arquivos) > 1 else arquivos[0]
            try:
                r = await tentar(lambda: client.send_file(destino, arq, caption=texto, parse_mode="md"))
            except MediaCaptionTooLongError:
                # Legenda passou do limite da conta: manda a mídia e o texto logo abaixo.
                r = await tentar(lambda: client.send_file(destino, arq))
                await tentar(so_texto)
        return (r[0] if isinstance(r, list) else r).id


class Avisos:
    """Manda avisos pelo bot, no máximo um por assunto a cada 6 horas."""

    def __init__(self, teleshare):
        self.ts = teleshare
        self.ultimo = {}

    async def __call__(self, conta, chave, texto, sempre=False):
        if not sempre and time.time() - self.ultimo.get(chave, 0) < 6 * 3600:
            return
        self.ultimo[chave] = time.time()
        logger.warning("Aviso do painel: %s", texto)
        client = self.ts.clients.get(conta)
        if not client:
            return
        try:
            eu = await client.get_me()
            await self.ts.bot_client.send_message(eu.id, texto)
        except Exception as e:
            logger.error(f"Não consegui mandar o aviso pelo bot: {e}")
