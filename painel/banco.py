# painel/banco.py
"""Tabelas e consultas do painel (canais, copys, publicações, links, histórico)."""
import hashlib
import json
import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone

from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

FUSO = timezone(timedelta(hours=-3))  # mesmo fuso fixo usado em teleshare.py

PADROES = {
    "pausado": False,
    "atraso_min": 4,          # segundos entre um canal e outro
    "atraso_max": 15,
    "variacao_min": 0,        # minutos aleatórios somados ao horário
    "copys_acabaram": "parar",  # parar | recomecar
    "copys_escopo": "canal",    # canal | todos
    "midia_regra": "rodada",    # rodada | dia | livre: quando a mídia pode sair em outro canal
    "midias_acabaram": "parar", # parar | texto
    "aviso_estoque": 10,
    "intervalo_links": 10,    # minutos
    "previa_link": True,
    "clickli_url": "https://clickli.pro",
    "clickli_chave": "",
}

# Posts que "gastam" a copy. 'incerto' conta: pode ter chegado no canal.
GASTOU = "('enviado','enviando','incerto')"

TABELAS = """
CREATE TABLE IF NOT EXISTS painel_links (
    id SERIAL PRIMARY KEY, conta TEXT NOT NULL, nome TEXT NOT NULL, slug TEXT NOT NULL,
    destino TEXT NOT NULL, reservas JSONB NOT NULL DEFAULT '[]', padrao BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'novo', falhas INTEGER NOT NULL DEFAULT 0, erro TEXT,
    verificado_em TIMESTAMPTZ, UNIQUE (conta, slug));
CREATE TABLE IF NOT EXISTS painel_trocas (
    id SERIAL PRIMARY KEY, link_id INTEGER NOT NULL REFERENCES painel_links(id) ON DELETE CASCADE,
    antigo TEXT NOT NULL, novo TEXT NOT NULL, motivo TEXT, em TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS painel_filas (
    id SERIAL PRIMARY KEY, conta TEXT NOT NULL, nome TEXT NOT NULL, canais TEXT[] NOT NULL,
    inicio INTEGER NOT NULL, intervalo INTEGER NOT NULL, repetir INTEGER NOT NULL DEFAULT 0,
    ate INTEGER NOT NULL DEFAULT 1439, dias INTEGER[] NOT NULL DEFAULT '{0,1,2,3,4,5,6}');
CREATE TABLE IF NOT EXISTS painel_canais (
    conta TEXT NOT NULL, chat_id TEXT NOT NULL, titulo TEXT NOT NULL DEFAULT '',
    ativo BOOLEAN NOT NULL DEFAULT FALSE, horarios INTEGER[] NOT NULL DEFAULT '{}',
    dias INTEGER[] NOT NULL DEFAULT '{0,1,2,3,4,5,6}', categoria TEXT NOT NULL DEFAULT '',
    link_id INTEGER REFERENCES painel_links(id) ON DELETE SET NULL, erro TEXT,
    alterado_em TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (conta, chat_id));
ALTER TABLE painel_canais ADD COLUMN IF NOT EXISTS fila_id INTEGER REFERENCES painel_filas(id) ON DELETE SET NULL;
CREATE TABLE IF NOT EXISTS painel_copys (
    id SERIAL PRIMARY KEY, conta TEXT NOT NULL, texto TEXT NOT NULL, marca TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT '', ativa BOOLEAN NOT NULL DEFAULT TRUE,
    apagada BOOLEAN NOT NULL DEFAULT FALSE, criada_em TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (conta, marca));
CREATE TABLE IF NOT EXISTS painel_publicacoes (
    id SERIAL PRIMARY KEY, conta TEXT NOT NULL, nome TEXT NOT NULL, midias JSONB NOT NULL DEFAULT '[]',
    miniatura TEXT, categoria TEXT NOT NULL DEFAULT '',
    link_id INTEGER REFERENCES painel_links(id) ON DELETE SET NULL,
    ativa BOOLEAN NOT NULL DEFAULT TRUE, apagada BOOLEAN NOT NULL DEFAULT FALSE,
    estado TEXT NOT NULL DEFAULT 'pronta', erro TEXT, criada_em TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS painel_posts (
    id SERIAL PRIMARY KEY, conta TEXT NOT NULL, chat_id TEXT NOT NULL, titulo TEXT NOT NULL DEFAULT '',
    vaga TEXT NOT NULL, copy_id INTEGER, publicacao_id INTEGER, status TEXT NOT NULL,
    erro TEXT, mensagem_id BIGINT, em TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (conta, chat_id, vaga));
ALTER TABLE painel_posts ADD COLUMN IF NOT EXISTS rodada TEXT;
CREATE INDEX IF NOT EXISTS painel_posts_copy ON painel_posts (conta, copy_id);
CREATE TABLE IF NOT EXISTS painel_ajustes (id INTEGER PRIMARY KEY, dados JSONB NOT NULL);
"""


def marca_do_texto(texto):
    """Identifica copys iguais mesmo com espaços/maiúsculas diferentes."""
    return hashlib.sha256(" ".join(texto.lower().split()).encode()).hexdigest()


def horarios_da_fila(fila):
    """{chat_id: [minutos]}: cada canal entra `intervalo` minutos depois do anterior."""
    n, passo, repetir = len(fila["canais"]), fila["intervalo"], fila["repetir"]
    if repetir and n * passo > repetir:
        raise ValueError(f"Uma rodada com {n} canais de {passo} em {passo} min leva {n * passo} min. "
                         f"Repita a cada {n * passo} min ou mais, ou diminua o intervalo.")
    rodadas = range(fila["inicio"], max(fila["ate"], fila["inicio"]) + 1, repetir) if repetir else [fila["inicio"]]
    if rodadas[-1] + (n - 1) * passo > 1439:
        raise ValueError("A fila passa da meia-noite. Comece mais cedo, diminua o intervalo ou divida em duas filas.")
    return {c: [r + i * passo for r in rodadas] for i, c in enumerate(fila["canais"])}


def distribuir(custos):
    """Método húngaro: coluna escolhida para cada linha com o menor custo total (linhas <= colunas)."""
    n, m = len(custos), len(custos[0])
    u, v, dono, caminho = [0] * (n + 1), [0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        dono[0], j0 = i, 0
        menor, usado = [float("inf")] * (m + 1), [False] * (m + 1)
        while True:
            usado[j0] = True
            i0, delta, j1 = dono[j0], float("inf"), 0
            for j in range(1, m + 1):
                if not usado[j]:
                    atual = custos[i0 - 1][j - 1] - u[i0] - v[j]
                    if atual < menor[j]:
                        menor[j], caminho[j] = atual, j0
                    if menor[j] < delta:
                        delta, j1 = menor[j], j
            for j in range(m + 1):
                if usado[j]:
                    u[dono[j]] += delta
                    v[j] -= delta
                else:
                    menor[j] -= delta
            j0 = j1
            if dono[j0] == 0:
                break
        while j0:
            dono[j0] = dono[caminho[j0]]
            j0 = caminho[j0]
    saida = [0] * n
    for j in range(1, m + 1):
        if dono[j]:
            saida[dono[j] - 1] = j - 1
    return saida


class Banco:
    """Uma conexão só, protegida por trava. Chame os métodos com asyncio.to_thread."""

    def __init__(self, conectar):
        self._conectar = conectar
        self._conn = None
        self._usado = 0
        self._trava = threading.RLock()

    def _abrir(self):
        if self._conn and not self._conn.closed and time.time() - self._usado > 30:
            try:
                with self._conn.cursor() as c:
                    c.execute("SELECT 1")
                self._conn.rollback()
            except Exception:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
        if not self._conn or self._conn.closed:
            self._conn = self._conectar()
        self._usado = time.time()
        return self._conn

    def transacao(self, funcao):
        with self._trava:
            conn = self._abrir()
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as c:
                    r = funcao(c)
                conn.commit()
                return r
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    self._conn = None
                raise

    def q(self, sql, params=()):
        def f(c):
            c.execute(sql, params)
            return [dict(x) for x in c.fetchall()] if c.description else c.rowcount
        return self.transacao(f)

    def um(self, sql, params=()):
        linhas = self.q(sql, params)
        return linhas[0] if linhas else None

    def iniciar(self):
        self.transacao(lambda c: c.execute(TABELAS))
        # O bot caiu no meio de um envio: não dá para saber se chegou, então não reenvia.
        self.q("UPDATE painel_posts SET status='incerto', erro='O bot reiniciou durante o envio' WHERE status='enviando'")
        self.q("UPDATE painel_publicacoes SET estado='erro', erro='O bot reiniciou durante o upload. Envie de novo.' WHERE estado='enviando'")

    # ---------- ajustes ----------
    def ajustes(self):
        linha = self.um("SELECT dados FROM painel_ajustes WHERE id=1")
        return {**PADROES, **(linha["dados"] if linha else {})}

    def salvar_ajustes(self, novos):
        dados = {**self.ajustes(), **{k: v for k, v in novos.items() if k in PADROES}}
        self.q("INSERT INTO painel_ajustes VALUES (1,%s) ON CONFLICT (id) DO UPDATE SET dados=EXCLUDED.dados",
               (json.dumps(dados),))
        return dados

    # ---------- filas ----------
    @staticmethod
    def aplicar_fila(c, fila):
        """Grava nos canais os horários calculados pela fila."""
        for chat, horas in horarios_da_fila(fila).items():
            c.execute("""UPDATE painel_canais SET fila_id=%s, horarios=%s, dias=%s, alterado_em=now()
                WHERE conta=%s AND chat_id=%s AND (fila_id IS DISTINCT FROM %s OR horarios<>%s OR dias<>%s)""",
                      (fila["id"], horas, fila["dias"], fila["conta"], chat, fila["id"], horas, fila["dias"]))

    def tirar_da_fila(self, c, conta, chats, menos=None):
        """Tira canais das filas em que estão; os seguintes sobem uma posição."""
        c.execute("SELECT * FROM painel_filas WHERE conta=%s AND canais && %s::text[] AND id IS DISTINCT FROM %s",
                  (conta, list(chats), menos))
        for fila in [dict(x) for x in c.fetchall()]:
            fila["canais"] = [x for x in fila["canais"] if x not in chats]
            if fila["canais"]:
                c.execute("UPDATE painel_filas SET canais=%s WHERE id=%s", (fila["canais"], fila["id"]))
                self.aplicar_fila(c, fila)
            else:
                c.execute("DELETE FROM painel_filas WHERE id=%s", (fila["id"],))
        c.execute("UPDATE painel_canais SET fila_id=NULL WHERE conta=%s AND chat_id = ANY(%s) AND fila_id IS DISTINCT FROM %s",
                  (conta, list(chats), menos))

    # ---------- copys ----------
    def importar_copys(self, conta, textos, categoria=""):
        novas = repetidas = 0

        def f(c):
            nonlocal novas, repetidas
            for t in textos:
                t = t.strip()
                if not t:
                    continue
                # Copy apagada e reenviada volta à ativa com o histórico de uso preservado.
                c.execute("""INSERT INTO painel_copys (conta,texto,marca,categoria) VALUES (%s,%s,%s,%s)
                    ON CONFLICT (conta,marca) DO UPDATE SET apagada=FALSE, ativa=TRUE, texto=EXCLUDED.texto,
                        categoria=EXCLUDED.categoria WHERE painel_copys.apagada RETURNING id""",
                          (conta, t, marca_do_texto(t), categoria))
                if c.fetchone():
                    novas += 1
                else:
                    repetidas += 1
        self.transacao(f)
        return {"novas": novas, "repetidas": repetidas}

    def copys_restantes(self, conta, escopo):
        """{chat_id: quantas copys ainda não saíram} para os canais da conta."""
        filtro = "p.chat_id=ca.chat_id AND" if escopo == "canal" else ""
        linhas = self.q(f"""SELECT ca.chat_id, count(co.id) AS n FROM painel_canais ca
            LEFT JOIN painel_copys co ON co.conta=ca.conta AND co.ativa AND NOT co.apagada
              AND (ca.categoria='' OR co.categoria=ca.categoria)
              AND NOT EXISTS (SELECT 1 FROM painel_posts p WHERE {filtro} p.conta=ca.conta
                              AND p.copy_id=co.id AND p.status IN {GASTOU})
            WHERE ca.conta=%s GROUP BY ca.chat_id""", (conta,))
        return {x["chat_id"]: x["n"] for x in linhas}

    # ---------- reserva de uma vaga (sorteio) ----------
    def reservar(self, canal, vaga, ajustes):
        """Reserva a vaga e sorteia publicação + copy. None se a vaga já foi usada."""
        conta, chat = canal["conta"], canal["chat_id"]
        local = agora().astimezone(FUSO)
        hoje = local.replace(hour=0, minute=0, second=0, microsecond=0)

        def achar_rodada(c):
            """(nome da rodada, canais que ainda vão publicar nela). Fora de fila, a rodada é o mesmo horário."""
            if vaga[:1] != "2":  # publicação manual
                return vaga, []
            minuto = int(vaga[11:13]) * 60 + int(vaga[14:16])
            fila = None
            if canal.get("fila_id"):
                c.execute("SELECT * FROM painel_filas WHERE id=%s", (canal["fila_id"],))
                fila = c.fetchone()
            if fila and chat in fila["canais"]:
                pos = fila["canais"].index(chat)
                nome, depois = f"{vaga[:10]} fila {fila['id']} {minuto - pos * fila['intervalo']}", fila["canais"][pos + 1:]
                c.execute("SELECT chat_id,categoria FROM painel_canais WHERE conta=%s AND ativo AND chat_id=ANY(%s)", (conta, depois))
            else:
                nome = vaga
                c.execute("""SELECT chat_id,categoria FROM painel_canais WHERE conta=%s AND ativo AND fila_id IS NULL
                    AND chat_id<>%s AND %s=ANY(horarios) AND %s=ANY(dias)""",
                          (conta, chat, minuto, datetime.strptime(vaga[:10], "%Y-%m-%d").weekday()))
            outros = [dict(x) for x in c.fetchall()]
            c.execute("SELECT chat_id FROM painel_posts WHERE conta=%s AND (vaga=%s OR rodada=%s)", (conta, vaga, nome))
            ja = {x["chat_id"] for x in c.fetchall()}
            return nome, [x for x in outros if x["chat_id"] not in ja]

        def por_rodada(c, pubs, faltam):
            """Escolhe pensando na rodada inteira, para cada canal receber mídia que ainda não teve
            (ou a que não vê há mais tempo) sem repetir entre os canais da rodada."""
            livres = [x for x in pubs if not x["mesma_hora"]]
            if not livres:
                return None
            c.execute("""SELECT id,categoria FROM painel_publicacoes WHERE conta=%s AND ativa AND NOT apagada AND estado='pronta'""", (conta,))
            todas = [dict(x) for x in c.fetchall()]
            c.execute(f"""SELECT DISTINCT publicacao_id AS id FROM painel_posts WHERE conta=%s AND (vaga=%s OR rodada=%s)
                AND publicacao_id IS NOT NULL AND status IN {GASTOU}""", (conta, vaga, rodada))
            usadas = {x["id"] for x in c.fetchall()}
            colunas = [x for x in todas if x["id"] not in usadas]
            random.shuffle(colunas)
            linhas = [{"chat_id": chat, "categoria": canal["categoria"]}] + faltam
            # Sem mídia para todos, os primeiros da rodada têm prioridade.
            linhas = linhas[:len(colunas)]
            c.execute(f"""SELECT chat_id, publicacao_id, max(id) AS ultimo FROM painel_posts WHERE conta=%s AND chat_id=ANY(%s)
                AND publicacao_id IS NOT NULL AND status IN {GASTOU} GROUP BY 1,2 ORDER BY ultimo DESC""",
                      (conta, [x["chat_id"] for x in linhas]))
            recencia = {}
            for x in c.fetchall():
                r = recencia.setdefault(x["chat_id"], {})
                r[x["publicacao_id"]] = len(r)  # 0 = a última que saiu no canal
            total = len(todas)
            # Desempate: a mídia menos usada sai primeiro, para nenhuma ficar acumulada para o fim do ciclo.
            c.execute(f"""SELECT publicacao_id AS id, count(*) AS n FROM painel_posts WHERE conta=%s
                AND publicacao_id IS NOT NULL AND status IN {GASTOU} GROUP BY 1""", (conta,))
            usos = {x["id"]: x["n"] for x in c.fetchall()}
            base = min(usos.get(x["id"], 0) for x in colunas)

            def custo(linha, pub):
                if linha["categoria"] and linha["categoria"] != pub["categoria"]:
                    return 10 ** 12
                pos = recencia.get(linha["chat_id"], {}).get(pub["id"])
                vista = 0 if pos is None else max(1, total - pos) ** 2
                return vista * 10 ** 4 + min(usos.get(pub["id"], 0) - base, 99) ** 2
            escolha = colunas[distribuir([[custo(l, x) for x in colunas] for l in linhas])[0]]["id"]
            return next((x for x in livres if x["id"] == escolha), None) or rodizio(livres)

        def sem_repetir_hoje(c, pubs):
            """Só mídias que nenhum OUTRO canal usou hoje, guardando uma para cada canal que ainda vai publicar."""
            livres = [x for x in pubs if not x["hoje"]]
            minhas = [x for x in pubs if x["hoje"] == [chat]]
            c.execute(f"""SELECT count(*) AS n FROM painel_canais k WHERE k.conta=%s AND k.ativo AND k.chat_id<>%s
                AND k.horarios<>'{{}}' AND %s = ANY(k.dias) AND (%s='' OR k.categoria='' OR k.categoria=%s)
                AND NOT EXISTS (SELECT 1 FROM painel_posts p WHERE p.conta=k.conta AND p.chat_id=k.chat_id
                    AND p.em >= %s AND p.publicacao_id IS NOT NULL AND p.status IN {GASTOU})""",
                      (conta, chat, local.weekday(), canal["categoria"], canal["categoria"], hoje))
            if minhas and len(livres) <= c.fetchone()["n"]:
                return minhas
            return livres or minhas

        def candidatos(c, tabela, coluna, extra=""):
            c.execute(f"""SELECT t.*,
                  (SELECT max(id) FROM painel_posts p WHERE p.conta=t.conta AND p.{coluna}=t.id
                     AND p.chat_id=%s AND p.status IN {GASTOU}) AS ultimo,
                  (SELECT count(*) FROM painel_posts p WHERE p.conta=t.conta AND p.{coluna}=t.id
                     AND p.status IN {GASTOU}) AS total,
                  EXISTS (SELECT 1 FROM painel_posts p WHERE p.conta=t.conta AND p.{coluna}=t.id
                     AND (p.vaga=%s OR p.rodada=%s) AND p.status IN {GASTOU}) AS mesma_hora,
                  ARRAY(SELECT DISTINCT p.chat_id FROM painel_posts p WHERE p.conta=t.conta AND p.{coluna}=t.id
                     AND p.em >= %s AND p.status IN {GASTOU}) AS hoje
                FROM {tabela} t WHERE t.conta=%s AND t.ativa AND NOT t.apagada {extra}
                  AND (%s='' OR t.categoria=%s)""",
                      (chat, vaga, rodada, hoje, conta, canal["categoria"], canal["categoria"]))
            return [dict(x) for x in c.fetchall()]

        def ineditos(lista):
            """Sorteia entre os menos usados, evitando o que já saiu em outro canal neste horário."""
            lista = [x for x in lista if not x["mesma_hora"]] or lista
            menor = min(x["total"] for x in lista)
            return random.choice([x for x in lista if x["total"] == menor])

        def rodizio(lista):
            """Evita o mesmo item em canais diferentes no mesmo horário; depois, os que não saem há mais tempo."""
            lista = [x for x in lista if not x["mesma_hora"]] or lista
            nunca = [x for x in lista if x["ultimo"] is None]
            if nunca:
                return ineditos(nunca)
            lista.sort(key=lambda x: x["ultimo"])
            return random.choice(lista[:(len(lista) + 1) // 2])

        rodada = vaga

        def f(c):
            nonlocal rodada
            c.execute("SELECT pg_advisory_xact_lock(727401)")
            c.execute("""INSERT INTO painel_posts (conta,chat_id,titulo,vaga,status) VALUES (%s,%s,%s,%s,'enviando')
                         ON CONFLICT DO NOTHING RETURNING id""", (conta, chat, canal["titulo"], vaga))
            linha = c.fetchone()
            if not linha:
                return None
            post = {"id": linha["id"], "copy": None, "publicacao": None}  # sem copy = não publica

            rodada, faltam = achar_rodada(c)
            c.execute("UPDATE painel_posts SET rodada=%s WHERE id=%s", (rodada, post["id"]))
            pubs = candidatos(c, "painel_publicacoes", "publicacao_id", "AND t.estado='pronta'")
            regra, escolhida = ajustes["midia_regra"], None
            if pubs:
                if regra == "rodada":
                    escolhida = por_rodada(c, pubs, faltam)
                else:
                    if regra == "dia":
                        pubs = sem_repetir_hoje(c, pubs)
                    escolhida = rodizio(pubs) if pubs else None
                if not escolhida and ajustes["midias_acabaram"] == "parar":
                    c.execute("UPDATE painel_posts SET status='sem_midia', erro=%s WHERE id=%s",
                              ("Todas as mídias já saíram em outros canais " + ("nesta rodada" if regra == "rodada" else "hoje"), post["id"]))
                    return post

            copys = candidatos(c, "painel_copys", "copy_id")
            por_canal = ajustes["copys_escopo"] == "canal"
            livres = [x for x in copys if (x["ultimo"] is None if por_canal else x["total"] == 0)]
            if livres:
                post["copy"] = ineditos(livres)
            elif copys and ajustes["copys_acabaram"] == "recomecar":
                post["copy"] = rodizio(copys)
            else:
                c.execute("UPDATE painel_posts SET status='sem_copy', erro=%s WHERE id=%s",
                          ("Todas as copys já foram usadas" if copys else "Nenhuma copy cadastrada para este canal",
                           post["id"]))
                return post

            post["publicacao"] = escolhida
            c.execute("UPDATE painel_posts SET copy_id=%s, publicacao_id=%s WHERE id=%s",
                      (post["copy"]["id"], post["publicacao"] and post["publicacao"]["id"], post["id"]))
            return post
        return self.transacao(f)

    def finalizar(self, post_id, status, erro=None, mensagem_id=None):
        self.q("UPDATE painel_posts SET status=%s, erro=%s, mensagem_id=%s, em=now() WHERE id=%s",
               (status, erro, mensagem_id, post_id))

    def link_do_post(self, canal, publicacao):
        """Link da publicação > link do canal > link padrão da conta."""
        alvo = (publicacao or {}).get("link_id") or canal.get("link_id")
        if alvo:
            return self.um("SELECT * FROM painel_links WHERE id=%s AND conta=%s", (alvo, canal["conta"]))
        return self.um("SELECT * FROM painel_links WHERE conta=%s AND padrao", (canal["conta"],))


def agora():
    return datetime.now(timezone.utc)
