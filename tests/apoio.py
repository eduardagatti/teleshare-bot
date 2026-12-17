"""Telegram e clickli de mentira, para testar sem publicar em canal real."""
import io, os, sys
from datetime import datetime, timezone
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from aiohttp import web
from PIL import Image
from telethon.errors import ChatWriteForbiddenError, FloodWaitError, UsernameNotOccupiedError
from telethon.tl.types import Channel, ChatAdminRights, ChatPhotoEmpty


class Cliente:
    def __init__(self):
        self.enviados, self.mortos, self.flood, self.sem_acesso, self.salvas = [], set(), False, set(), {}
        self.dialogos = [NS(id=-1001000 - i, name=n, entity=Channel(id=1000 + i, title=n, photo=ChatPhotoEmpty(), date=None, broadcast=True,
            creator=i != 9, participants_count=1200 * (i + 1))) for i, n in enumerate(
            ["Ofertas do Dia", "Achadinhos VIP", "Cupons Relâmpago", "Moda e Beleza", "Tech Promo", "Casa e Cozinha", "Games Baratos", "Pet Ofertas", "Viagens Low Cost", "Canal de Notícias"])]
    def is_connected(self): return True
    async def get_input_entity(self, x): return x
    async def get_me(self): return NS(id=1)
    async def get_messages(self, quem, ids): return [self.salvas.get(i) for i in ids] if isinstance(ids, list) else self.salvas.get(ids)
    async def iter_dialogs(self):
        for d in self.dialogos: yield d
    async def iter_messages(self, quem, limit):
        for m in reversed(list(self.salvas.values())): yield m
    async def download_media(self, m, tipo, thumb=None):
        b = io.BytesIO(); Image.new("RGB", (600, 400), "#f0701f").save(b, "JPEG"); return b.getvalue()
    async def _enviar(self, chat, texto, midia):
        if chat in self.sem_acesso: raise ChatWriteForbiddenError(None)
        self.enviados.append((chat, texto, midia)); return NS(id=len(self.enviados))
    async def send_message(self, chat, texto, **k): return await self._enviar(chat, texto, None)
    async def send_file(self, chat, arq, caption="", **k):
        if chat == "me":
            i = len(self.salvas) + 1
            self.salvas[i] = NS(id=i, media=f"midia{i}", photo=True, video=None, gif=None, raw_text=caption, grouped_id=None, date=datetime.now(timezone.utc))
            return self.salvas[i]
        return await self._enviar(chat, caption, arq)
    async def __call__(self, req):
        if self.flood: raise FloodWaitError(None, capture=500)
        if getattr(req, "username", None) in self.mortos: raise UsernameNotOccupiedError(None)
        return NS(chats=[], users=[])


class Bot:
    def __init__(self): self.avisos = []
    async def send_message(self, quem, texto, **k): self.avisos.append(texto)


async def clickli(porta, links, estado):
    def auth(r):
        if r.headers.get("Authorization") != "Bearer chave-teste": raise web.HTTPUnauthorized()
    async def lista(r): auth(r); return web.json_response({"links": [{"slug": s, "url": u} for s, u in links.items()]})
    async def um(r):
        auth(r); s = r.match_info["s"]
        if estado.get("fora"): raise web.HTTPServiceUnavailable()
        if s not in links: return web.json_response({"error": "x"}, status=404)
        if r.method == "PATCH": links[s] = (await r.json())["url"]
        return web.json_response({"slug": s, "url": links[s]})
    async def cria(r):
        auth(r); d = await r.json()
        if d["slug"] in links: return web.json_response({"error": "x"}, status=409)
        links[d["slug"]] = d["url"]; return web.json_response(d, status=201)
    app = web.Application(); app.add_routes([web.get("/api/v1/links", lista), web.post("/api/v1/links", cria), web.get("/api/v1/links/{s}", um), web.patch("/api/v1/links/{s}", um)])
    run = web.AppRunner(app); await run.setup(); await web.TCPSite(run, "127.0.0.1", porta).start(); return run


def montar():
    """Painel completo em cima do banco de teste (DATABASE_URL precisa conter 'teste')."""
    assert "teste" in os.environ["DATABASE_URL"], "Use um banco de teste!"
    from painel.servidor import Painel
    from session_storage import SessionStorage
    from utils.storage import Storage
    import tempfile
    d = tempfile.mkdtemp(); ss = SessionStorage()
    with ss.get_connection() as c, c.cursor() as k:
        k.execute("DROP TABLE IF EXISTS painel_trocas,painel_canais,painel_copys,painel_publicacoes,painel_posts,painel_ajustes,painel_filas,painel_links CASCADE; TRUNCATE scheduled_messages, telethon_sessions")
    cli, bot = Cliente(), Bot()
    ts = NS(clients={"5511999990000": cli}, pending_clients={}, bot_client=bot, session_storage=ss, storage=Storage(d + "/r.json", d + "/u.json"))
    return Painel(ts), cli, bot
