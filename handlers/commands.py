# handlers/commands.py
import logging
import os
import base64
import subprocess
import json
import re
import copy
from telethon import events, Button
from telethon.tl import functions, types
from utils.filters import validate_phone_number
# REMOVIDO DAQUI PARA EVITAR CICLO: from handlers.messages import setup_message_handlers
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError, MessageNotModifiedError, QueryIdInvalidError
from datetime import datetime, time, timezone
from dateutil.tz import gettz
from dateutil.parser import parse

# --- IMPORTAÇÃO DE ENTIDADES PARA FORMATAÇÃO ---
from telethon.tl.types import (
    DocumentAttributeVideo,
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike,
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre,
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntityMention,
    MessageEntityUrl, MessageEntityEmail, MessageEntityBotCommand,
    MessageEntitySpoiler, InputDocument, InputPhoto
)

logger = logging.getLogger(__name__)

user_states = {}

def extract_video_metadata(file_path):
    """Extrai metadados reais do vídeo corrigindo a rotação para Telegram."""
    try:
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration,tags:format=duration",
            "-of", "json", file_path
        ]
        process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        data = json.loads(process.stdout.decode('utf-8'))
        stream = data['streams'][0]
        width = int(stream.get('width', 0))
        height = int(stream.get('height', 0))
        duration = float(stream.get('duration') or data.get('format', {}).get('duration', 0))
        tags = stream.get('tags', {})
        rotate = int(tags.get('rotate', 0))
        if rotate in [90, 270]:
            width, height = height, width
        return DocumentAttributeVideo(duration=int(duration), w=width, h=height, supports_streaming=True)
    except Exception as e:
        logger.error(f"Erro ao extrair metadados com ffmpeg: {e}")
        return None

# --- RECONSTRUTOR DE ENTIDADES (JSON -> TELETHON) ---
def deserialize_entities(entities_data):
    """Converte a lista de dicionários do banco de volta para objetos Telethon."""
    if not entities_data: return []
    entities = []
    for e in entities_data:
        etype = e.get('type')
        offset = e.get('offset')
        length = e.get('length')
        
        if etype == 'MessageEntityBold':
            entities.append(MessageEntityBold(offset, length))
        elif etype == 'MessageEntityItalic':
            entities.append(MessageEntityItalic(offset, length))
        elif etype == 'MessageEntityStrike':
            entities.append(MessageEntityStrike(offset, length))
        elif etype == 'MessageEntityUnderline':
            entities.append(MessageEntityUnderline(offset, length))
        elif etype == 'MessageEntityCode':
            entities.append(MessageEntityCode(offset, length))
        elif etype == 'MessageEntityPre':
            entities.append(MessageEntityPre(offset, length, language=e.get('language', '')))
        elif etype == 'MessageEntityTextUrl':
            entities.append(MessageEntityTextUrl(offset, length, url=e.get('url', '')))
        elif etype == 'MessageEntityCustomEmoji':
            doc_id = int(e.get('document_id', 0))
            entities.append(MessageEntityCustomEmoji(offset, length, document_id=doc_id))
        elif etype == 'MessageEntitySpoiler':
            entities.append(MessageEntitySpoiler(offset, length))
        elif etype == 'MessageEntityMention':
            entities.append(MessageEntityMention(offset, length))
        elif etype == 'MessageEntityUrl':
            entities.append(MessageEntityUrl(offset, length))
        elif etype == 'MessageEntityEmail':
            entities.append(MessageEntityEmail(offset, length))
            
    return entities

# --- EXTRATOR DE LINKS ÚNICOS (CORRIGIDO E BLINDADO V4 - COM SUPORTE A @) ---
def get_unique_links(msg_data):
    """Retorna uma lista de strings com todos os URLs e @Mentions únicos encontrados."""
    found_links = set()
    text = msg_data.get('text', '')
    entities = msg_data.get('entities', [])
    
    # 1. Links em Entidades (Hyperlinks escondidos)
    for ent in entities:
        if ent.get('type') == 'MessageEntityTextUrl':
            if ent.get('url'): found_links.add(ent['url'])
            
    # 2. Links no Texto (REGEX UNIFICADA + @MENTIONS)
    # Captura:
    # (1) URLs http/https
    # (2) Links curtos t.me/telegram.me (com suporte a pastas e convites +)
    # (3) Mentions (@usuario) - Regra do Telegram: letra no inicio, min 5 chars
    url_pattern = r'(https?://[a-zA-Z0-9\-\._~:/?#\[\]@!$&\'()*+,;=%]+)|((?:t|telegram)\.me/[a-zA-Z0-9\-\._~:/?#\[\]@!$&\'()*+,;=%]+)|(@[a-zA-Z][a-zA-Z0-9_]{4,31})'
    
    for match in re.finditer(url_pattern, text):
        link = match.group(0)
        
        # Se for @mention, adiciona direto (sem https) e segue
        if link.startswith('@'):
            found_links.add(link)
            continue

        # Limpeza de pontuação final para URLs
        while link and link[-1] in {'.', ',', ')', ']', '!', '?'}:
            link = link[:-1]

        # Padroniza links t.me com https (só se não for @)
        if link.startswith('t.me/') or link.startswith('telegram.me/'):
            if not link.startswith('http'):
                link = 'https://' + link
        
        found_links.add(link)
        
    return sorted(list(found_links))

# --- DETECTOR DE LINKS TELEGRAM (ATUALIZADO) ---
def get_telegram_links(msg_data):
    """Filtra apenas links do Telegram (t.me) E @mentions."""
    all_links = get_unique_links(msg_data)
    # Agora aceita t.me, telegram.me OU strings começando com @
    tg_links = [l for l in all_links if "t.me/" in l or "telegram.me/" in l or l.startswith("@")]
    return tg_links

# --- GERADORES DE INTERFACE (MENUS) ---

def get_main_menu():
    """Retorna o teclado do menu principal."""
    return [
        [Button.inline("📱 Conectar Conta", b"menu_connect"), Button.inline("🔄 Gerenciar Repasses", b"menu_redir")],
        [Button.inline("📅 Agendamentos", b"menu_sched"), Button.inline("💬 Meus Chats", b"menu_chats")],
        [Button.inline("⚙️ Configurações", b"menu_config"), Button.inline("💾 Fazer Backup", b"menu_backup")],
        [Button.inline("❓ Ajuda / Comandos", b"menu_help")]
    ]

def get_back_button(target):
    """Retorna um botão de voltar padrão."""
    return [Button.inline("🔙 Voltar", target)]

# --- FUNÇÃO AUXILIAR DE FORMATAÇÃO DE HORÁRIO ---
def format_schedule_label(msg, for_detail=False):
    """Gera uma string de horário."""
    try:
        tz_local = gettz("America/Porto_Velho")
        stype = msg['schedule_type'].capitalize()
        
        if msg['schedule_type'] == 'daily' and msg['daily_time']:
            t = msg['daily_time']
            if for_detail:
                return t.strftime('%H:%M') 
            return f"{stype} {t.strftime('%H:%M')}"
            
        elif msg['schedule_type'] == 'once' and msg['schedule_time']:
            dt = msg['schedule_time']
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_local = dt.astimezone(tz_local)
            
            if for_detail:
                return dt_local.strftime('%d/%m/%y | %H:%M')
            return f"{stype} {dt_local.strftime('%d/%m/%y | %H:%M')}"
            
        return "(Sem horário)" if for_detail else f"{stype} (Sem horário)"
    except Exception as e:
        return "?"

# --- NOVA FUNÇÃO: Analisar links em massa ---
def analyze_links_bulk(messages):
    """Retorna um dict: {'link': count} com todos os links únicos encontrados."""
    link_counts = {}
    for msg in messages:
        links = get_unique_links(msg['message_data'])
        for link in links:
            link_counts[link] = link_counts.get(link, 0) + 1
    return link_counts

# --- NOVA FUNÇÃO: Aplicar substituições ---
def apply_replacements(message_data, replacements):
    """Aplica o dicionário de substituições em texto, entidades e botões."""
    if not replacements: return message_data
    
    new_data = copy.deepcopy(message_data) # Cria cópia para não alterar o original
    
    for old_link, new_link in replacements.items():
        # 1. Substituir no Texto
        if new_data.get('text'):
            new_data['text'] = new_data['text'].replace(old_link, new_link)
            # Tenta versão sem https também
            simple_old = old_link.replace("https://", "").replace("http://", "")
            if simple_old != old_link:
                new_data['text'] = new_data['text'].replace(simple_old, new_link)

        # 2. Substituir nas Entidades (Hyperlinks)
        if 'entities' in new_data:
            for ent in new_data['entities']:
                if ent.get('type') == 'MessageEntityTextUrl':
                    if ent.get('url') == old_link:
                        ent['url'] = new_link
        
        # 3. Substituir nos Botões
        if 'buttons' in new_data:
            for btn in new_data['buttons']:
                if btn.get('url') == old_link:
                    btn['url'] = new_link
                    
    return new_data

async def setup_command_handlers(client, storage, teleshare):

    # --- FUNÇÃO AUXILIAR BLINDADA ---
    async def render_group_view(event, phone, target_rid):
        """Renderiza a lista de agendamentos protegida contra erros de edição."""
        try:
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            msgs_in_group = [m for m in scheduled if target_rid in m['redirection_ids']]
            
            settings = teleshare.session_storage.get_bot_settings(phone)
            sort_mode = settings.get('sched_sort', 'time') 

            # Ordenação
            if sort_mode == 'time':
                def sort_key(m):
                    if m.get('schedule_type') == 'daily':
                        t = m.get('daily_time')
                        return (0, t) if t else (0, time(0,0))
                    else:
                        dt = m.get('schedule_time')
                        if not dt: return (1, datetime.min.replace(tzinfo=timezone.utc))
                        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
                        return (1, dt)
                msgs_in_group.sort(key=sort_key)
            elif sort_mode == 'newest':
                msgs_in_group.sort(key=lambda m: m['id'], reverse=True)
            elif sort_mode == 'oldest':
                msgs_in_group.sort(key=lambda m: m['id'])
            elif sort_mode == 'id': 
                msgs_in_group.sort(key=lambda m: m['id'])

            # Botões
            btns = []
            count_active = sum(1 for m in msgs_in_group if m['active'])
            count_paused = sum(1 for m in msgs_in_group if not m['active'])

            if not msgs_in_group:
                btns.append([Button.inline("📥 Importar de Outro Sistema", f"sched_import_menu:{target_rid}".encode())])
                btns.append([Button.inline("🔙 Voltar", b"sched_list")])
                text = f"📭 **{target_rid} está vazio.**\nImporte mensagens para começar:"
            else:
                # 1. Mensagens individuais
                for msg in msgs_in_group:
                    icon = "🟢" if msg['active'] else "⏸️"
                    label = f"{icon} ID: {msg['id']}" if sort_mode == 'id' else f"{icon} {format_schedule_label(msg)}"
                    btns.append([Button.inline(label, f"manage_sched:{msg['id']}".encode())])
                
                # 2. Ativar/Pausar Todos
                btns.append([
                    Button.inline("✅ Ativar Todos", f"set_group_active:{target_rid}:1".encode()),
                    Button.inline("⛔ Pausar Todos", f"set_group_active:{target_rid}:0".encode())
                ])
                
                # 3. Importar de Outro Sistema (Subiu na hierarquia)
                btns.append([Button.inline("📥 Importar de Outro Sistema", f"sched_import_menu:{target_rid}".encode())])
                
                # 4. Excluir Todos
                btns.append([Button.inline("🗑️ Excluir Todos", f"del_group_conf:{target_rid}".encode())])

                # 5. Exclusões Parciais (Agora abaixo de Excluir Todos)
                if count_active > 0 and count_paused > 0:
                    btns.append([
                        Button.inline("🗑️ Só Ativas", f"del_status_conf:{target_rid}:1".encode()),
                        Button.inline("🗑️ Só Pausadas", f"del_status_conf:{target_rid}:0".encode())
                    ])

                # 6. Voltar para Sistemas
                btns.append([Button.inline("🔙 Voltar p/ Sistemas", b"sched_list")])
                
                sort_names = {'time': 'Horário', 'newest': 'Recente', 'oldest': 'Antigo', 'id': 'ID'}
                current_sort_name = sort_names.get(sort_mode, 'Horário')
                text = f"📂 **Agendamentos de: `{target_rid}`**\n⚡ Ordenação: **{current_sort_name}**\n🟢 = Ativo | ⏸️ = Pausado"

            # TENTA EDITAR
            await event.edit(text, buttons=btns)

        except MessageNotModifiedError:
            try: await event.answer()
            except: pass
        except QueryIdInvalidError:
            pass
        except Exception as e:
            logger.error(f"Erro render_group_view: {e}")
            try: await event.answer("Erro ao atualizar lista.")
            except: pas

    # --- HELPER: MENU DE CONFIGURAÇÃO DE AGENDAMENTOS ---
    async def render_sched_settings(event, phone):
        settings = teleshare.session_storage.get_bot_settings(phone)
        curr = settings.get('sched_sort', 'time')
        def check(val): return "✅" if curr == val else "⬜"

        await event.edit(
            "📅 **Ordenar Agendamentos**\n\n"
            "Escolha como deseja listar suas mensagens agendadas:",
            buttons=[
                [Button.inline(f"{check('time')} Por Horário (Padrão)", b"set_cfg:sched:time")],
                [Button.inline(f"{check('newest')} Do Mais Recente", b"set_cfg:sched:newest")],
                [Button.inline(f"{check('oldest')} Do Mais Antigo", b"set_cfg:sched:oldest")],
                [Button.inline(f"{check('id')} Por ID", b"set_cfg:sched:id")],
                [Button.inline("🔙 Voltar", b"menu_config")]
            ]
        )

    # --- HELPER: MENU DE CONFIGURAÇÃO DE REPASSES ---
    async def render_redir_settings(event, phone):
        settings = teleshare.session_storage.get_bot_settings(phone)
        curr = settings.get('redir_sort', 'newest')
        def check(val): return "✅" if curr == val else "⬜"

        await event.edit(
            "🔄 **Ordenar Repasses**\n\n"
            "Escolha a ordem da lista de sistemas:",
            buttons=[
                [Button.inline(f"{check('newest')} Mais Recentes Primeiro", b"set_cfg:redir:newest")],
                [Button.inline(f"{check('oldest')} Mais Antigos Primeiro", b"set_cfg:redir:oldest")],
                [Button.inline(f"{check('alpha')} Ordem Alfabética (A-Z)", b"set_cfg:redir:alpha")],
                [Button.inline("🔙 Voltar", b"menu_config")]
            ]
        )
    # -----------------------------------------------------------------

    @client.on(events.CallbackQuery)
    async def callback_handler(event):
        try:
            data = event.data.decode('utf-8')
        except:
            return 
            
        user_id = event.sender_id
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == user_id:
                    phone = p
                    break
            except: continue

        if data == "menu_main":
            user_states.pop(user_id, None)
            await event.edit("🤖 **Painel de Controle TeleShare**\n\nEscolha uma opção para começar:", buttons=get_main_menu())

        # --- IMPORTAÇÃO INTELIGENTE (NOVO BLOCO ATUALIZADO COM STATUS) ---
        
        elif data.startswith("sched_import_menu:"):
            target_rid = data.split(":")[1]
            redirs = storage.get_redirections(phone)
            
            # Filtra para não mostrar o próprio sistema
            others = [r for r in redirs.keys() if r != target_rid]
            
            if not others:
                await event.answer("Você precisa ter pelo menos mais um sistema criado para importar.", alert=True)
                return

            btns = []
            for src in others:
                # Botão: sched_imp_src:TARGET:SOURCE
                btns.append([Button.inline(f"📥 De: {src}", f"sched_imp_src:{target_rid}:{src}".encode())])
            btns.append([Button.inline("🔙 Cancelar", f"sched_group:{target_rid}".encode())])
            
            await event.edit(f"📥 **Importar para `{target_rid}`**\n\nSelecione de qual sistema você quer copiar as mensagens:", buttons=btns)

        elif data.startswith("sched_imp_src:"):
            parts = data.split(":")
            target_rid = parts[1]
            source_rid = parts[2]
            
            # Recupera mensagens da FONTE
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            msgs_to_copy = [m for m in scheduled if source_rid in m['redirection_ids']]
            
            if not msgs_to_copy:
                await event.answer("O sistema de origem não tem mensagens agendadas.", alert=True)
                return

            # ETAPA 1: Perguntar Status (Ativo ou Pausado)
            # Salvamos temporariamente o contexto da importação
            user_states[user_id] = {
                "temp_import_data": {
                    "phone": phone,
                    "target_rid": target_rid,
                    "source_rid": source_rid,
                    "msgs_to_copy": msgs_to_copy
                }
            }
            
            await event.edit(
                f"⚙️ **Configuração de Importação**\n\n"
                f"Origem: `{source_rid}`\n"
                f"Destino: `{target_rid}`\n"
                f"Quantidade: **{len(msgs_to_copy)} mensagens**\n\n"
                "Como você quer que as novas mensagens sejam criadas?",
                buttons=[
                    [Button.inline("🟢 Ativas (Prontas)", b"sched_imp_st:1")],
                    [Button.inline("⏸️ Pausadas (Para editar)", b"sched_imp_st:0")],
                    [Button.inline("❌ Cancelar", f"sched_group:{target_rid}".encode())]
                ]
            )

        elif data.startswith("sched_imp_st:"):
            # ETAPA 2: Análise de Links
            active_choice = (data.split(":")[1] == "1")
            
            state_data = user_states.get(user_id, {}).get("temp_import_data")
            if not state_data:
                await event.answer("Sessão expirada. Comece novamente.", alert=True)
                return

            # Análise inicial de Links
            link_counts = analyze_links_bulk(state_data["msgs_to_copy"])
            
            # Prepara o estado completo para o Wizard
            user_states[user_id] = {
                "state": "import_wizard_processing",
                "phone": state_data["phone"],
                "target_rid": state_data["target_rid"],
                "source_rid": state_data["source_rid"],
                "msgs_to_copy": state_data["msgs_to_copy"],
                "link_groups_queue": list(link_counts.items()), # Lista de tuplas (link, count)
                "replacements": {}, # Dict {old: new}
                "import_active_status": active_choice # Salva a escolha do usuário
            }
            
            status_txt = "🟢 Ativas" if active_choice else "⏸️ Pausadas"
            
            txt = (f"🔗 **Análise de Links**\n\n"
                   f"Status escolhido: **{status_txt}**\n"
                   "Agora vamos verificar os links contidos nas mensagens.\n\n"
                   "Deseja iniciar o assistente de substituição de links?")
            
            btns = [
                [Button.inline("✅ Sim, analisar links", b"sched_imp_wiz_start")],
                [Button.inline("⏩ Não, copiar direto", b"sched_imp_do")],
                [Button.inline("❌ Cancelar Tudo", f"sched_group:{state_data['target_rid']}".encode())]
            ]
            await event.edit(txt, buttons=btns)

        # --- WIZARD: INÍCIO/PRÓXIMO (VERSÃO UNIFICADA E SEM RECURSÃO) ---
        elif data == "sched_imp_wiz_start":
            state = user_states.get(user_id)
            if not state: return
            
            # Se a fila estiver vazia, renderiza o resumo diretamente
            if not state.get("link_groups_queue"):
                reps = state.get("replacements", {})
                count = len(state.get("msgs_to_copy", []))
                status = "🟢 Ativas" if state.get("import_active_status") else "⏸️ Pausadas"
                rep_text = "Nenhuma substituição." if not reps else "\n".join([f"`{k}` ➔ `{v}`" for k, v in reps.items()])
                
                await event.edit(
                    f"📝 **Resumo da Importação**\n\n"
                    f"📦 **{count} Mensagens** serão copiadas.\n"
                    f"⚙️ Status Inicial: **{status}**\n"
                    f"🔄 **Substituições:**\n{rep_text}\n\n"
                    "Confirmar operação?",
                    buttons=[
                        [Button.inline("✅ Confirmar e Copiar", b"sched_imp_do")],
                        [Button.inline("❌ Cancelar", f"sched_group:{state['target_rid']}".encode())]
                    ]
                )
                return
            
            # Se ainda houver links, mostra o próximo
            link, count = state["link_groups_queue"][0]
            await event.edit(
                f"🔗 **Link Encontrado**\n\n"
                f"`{link}`\n\n"
                f"Presente em **{count}** mensagens.\n"
                "Deseja substituí-lo nessas cópias?",
                buttons=[
                    [Button.inline("✏️ Sim", b"sched_imp_yes"), Button.inline("⏩ Não", b"sched_imp_no")],
                    [Button.inline("❌ Cancelar Tudo", f"sched_group:{state['target_rid']}".encode())]
                ]
            )

        # --- WIZARD: SIM (SUBSTITUIR) - CORRIGIDO ---
        elif data == "sched_imp_yes":
            state = user_states.get(user_id)
            if not state: return

            # Verifica se há link para editar sem usar recursão
            if not state.get("link_groups_queue"):
                # Se por erro chegar aqui sem fila, apenas encerra o wizard
                await event.answer("Nenhum link pendente.", alert=True)
                return

            link, count = state["link_groups_queue"][0]
            state["state"] = "waiting_import_link_replacement"
            state["current_link_edit"] = link
            
            await event.edit(
                f"✏️ **Substituição de Link**\n\n"
                f"Velho: `{link}`\n\n"
                "Envie agora o **NOVO LINK** para usar no lugar dele.",
                buttons=[[Button.inline("🔙 Voltar", b"sched_imp_wiz_start")]]
            )

        # --- WIZARD: NÃO (PULAR) - CORRIGIDO ---
        elif data == "sched_imp_no":
            try: await event.answer()
            except: pass

            state = user_states.get(user_id)
            if not state: return
            
            # 1. Remove o item atual da fila (Pula a substituição deste link)
            if state.get("link_groups_queue"):
                state["link_groups_queue"].pop(0)
            
            # 2. Em vez de chamar o handler de novo, verificamos o que mostrar agora
            if not state.get("link_groups_queue"):
                # SE ACABOU A FILA: Mostrar o Resumo (Cópia da lógica do sched_imp_summ)
                reps = state.get("replacements", {})
                count = len(state["msgs_to_copy"])
                status = "🟢 Ativas" if state["import_active_status"] else "⏸️ Pausadas"
                
                rep_text = "Nenhuma substituição."
                if reps:
                    rep_text = "\n".join([f"`{k}` ➔ `{v}`" for k, v in reps.items()])
                
                await event.edit(
                    f"📝 **Resumo da Importação**\n\n"
                    f"📦 **{count} Mensagens** serão copiadas.\n"
                    f"⚙️ Status Inicial: **{status}**\n"
                    f"🔄 **Substituições de Link:**\n{rep_text}\n\n"
                    "Confirmar operação?",
                    buttons=[
                        [Button.inline("✅ Confirmar e Copiar", b"sched_imp_do")],
                        [Button.inline("❌ Cancelar", f"sched_group:{state['target_rid']}".encode())]
                    ]
                )
            else:
                # SE AINDA TEM LINKS: Mostrar o próximo (Cópia da lógica do sched_imp_wiz_start)
                link, count = state["link_groups_queue"][0]
                await event.edit(
                    f"🔗 **Link Encontrado**\n\n"
                    f"`{link}`\n\n"
                    f"Presente em **{count}** mensagens.\n"
                    "Deseja substituí-lo nessas cópias?",
                    buttons=[
                        [Button.inline("✏️ Sim", b"sched_imp_yes"), Button.inline("⏩ Não", b"sched_imp_no")],
                        [Button.inline("❌ Cancelar Tudo", f"sched_group:{state['target_rid']}".encode())]
                    ]
                )

        elif data == "sched_imp_summ":
            state = user_states.get(user_id)
            reps = state["replacements"]
            count = len(state["msgs_to_copy"])
            status = "🟢 Ativas" if state["import_active_status"] else "⏸️ Pausadas"
            
            rep_text = "Nenhuma substituição."
            if reps:
                rep_text = "\n".join([f"`{k}` ➔ `{v}`" for k, v in reps.items()])
            
            await event.edit(
                f"📝 **Resumo da Importação**\n\n"
                f"📦 **{count} Mensagens** serão copiadas.\n"
                f"⚙️ Status Inicial: **{status}**\n"
                f"🔄 **Substituições de Link:**\n{rep_text}\n\n"
                "Confirmar operação?",
                buttons=[
                    [Button.inline("✅ Confirmar e Copiar", b"sched_imp_do")],
                    [Button.inline("❌ Cancelar", f"sched_group:{state['target_rid']}".encode())]
                ]
            )

        elif data == "sched_imp_do":
            state = user_states.get(user_id)
            if not state: 
                await event.answer("Sessão expirada.", alert=True)
                return
            
            msgs = state["msgs_to_copy"]
            replacements = state.get("replacements", {})
            phone = state["phone"]
            target_rid = state["target_rid"]
            active_status = state.get("import_active_status", False) # Padrão False se der erro
            
            await event.edit("⏳ Clonando e processando... Aguarde.")
            
            mapping = [] # Lista de tuplas (Old ID, New ID)
            
            try:
                for msg in msgs:
                    old_id = msg['id']
                    
                    # 1. Copia Dados
                    new_data = copy.deepcopy(msg['message_data'])
                    
                    # 2. Aplica Substituições
                    if replacements:
                        new_data = apply_replacements(new_data, replacements)
                    
                    # 3. Salva como NOVO registro
                    new_id = teleshare.session_storage.save_scheduled_message(
                        phone, 
                        [target_rid],  # Array com o novo destino
                        new_data, 
                        msg['schedule_type'], 
                        msg['schedule_time'], 
                        msg['daily_time']
                    )
                    
                    if new_id:
                        # 4. Atualiza o status conforme escolha
                        teleshare.session_storage.set_scheduled_message_active(new_id, active_status)
                        mapping.append(f"{old_id}➔{new_id}")
            except Exception as e:
                logger.error(f"Erro na importação: {e}")
                await event.answer(f"Erro ao importar: {e}", alert=True)
            
            # Relatório Final
            report = ", ".join(mapping)
            if len(report) > 3000: report = report[:3000] + "..."
            
            await event.edit(
                f"✅ **Importação Concluída!**\n\n"
                f"Mensagens copiadas para `{target_rid}`:\n"
                f"**Origem ➔ Novo ID**\n"
                f"`{report}`",
                buttons=[[Button.inline("🔙 Voltar para Pasta", f"sched_group:{target_rid}".encode())]]
            )
            
            del user_states[user_id]

        # -----------------------------------------------

        # --- MENU DE CONFIGURAÇÕES ---
        elif data == "menu_config":
            await event.edit(
                "⚙️ **Configurações de Visualização**\n\n"
                "Personalize como as listas são exibidas para você.",
                buttons=[
                    [Button.inline("📅 Ordenar Agendamentos", b"conf_sched_menu")],
                    [Button.inline("🔄 Ordenar Repasses", b"conf_redir_menu")],
                    [Button.inline("🔙 Voltar ao Menu", b"menu_main")]
                ]
            )

        # --- SUB-MENUS DE CONFIGURAÇÃO (Usando as Helpers) ---
        elif data == "conf_sched_menu":
            await render_sched_settings(event, phone)

        elif data == "conf_redir_menu":
            await render_redir_settings(event, phone)

        # --- AÇÃO: SALVAR CONFIGURAÇÃO (Atualiza visual em tempo real) ---
        elif data.startswith("set_cfg:"):
            parts = data.split(":")
            category = parts[1] # sched ou redir
            value = parts[2]
            
            key = f"{category}_sort"
            teleshare.session_storage.update_bot_setting(phone, key, value)
            
            # Feedback visual e reload imediato
            await event.answer("✅ Preferência salva!", alert=False)
            
            if category == "sched":
                await render_sched_settings(event, phone)
            else:
                await render_redir_settings(event, phone)

        # --- HANDLER PARA CADASTRAR NOVO LINK RESERVA (DO BOTÃO DE ALERTA) ---
        elif data.startswith("newbkp:"):
            msg_id_str = data.split(':')[1]
            try:
                msg_id = int(msg_id_str)
                user_states[user_id] = {
                    'state': 'AWAITING_NEW_BACKUP_LINK_FIX',
                    'target_msg_id': msg_id,
                    'phone': phone,
                    'teleshare': teleshare
                }
                
                await event.respond(
                    "🔗 **Cadastro de Novo Link Reserva**\n\n"
                    "Por favor, envie agora o **NOVO Link Reserva** (ex: `https://t.me/novocanal`).\n\n"
                    "ℹ️ _Este link será aplicado automaticamente a esta mensagem e a todas as outras que compartilham os mesmos links principais._"
                )
                await event.delete()
                
            except Exception as e:
                logger.error(f"Erro callback newbkp: {e}")
                await event.answer("❌ Erro ao processar solicitação.", alert=True)

        elif data == "menu_connect":
            user_states[user_id] = {"state": "waiting_phone", "teleshare": teleshare}
            await event.edit(
                "📱 **Conectar Nova Conta**\n\n"
                "Por favor, envie o número de telefone no formato internacional.\n"
                "Exemplo: `5511987654321`",
                buttons=get_back_button(b"menu_main")
            )

        elif data == "menu_redir":
            await event.edit("🔄 **Menu de Repasses**\n\nO que você deseja fazer?", buttons=[
                [Button.inline("📋 Listar / Editar Repasses", b"redir_list")],
                [Button.inline("➕ Criar Novo Repasse", b"redir_add")],
                [Button.inline("🔙 Voltar ao Menu", b"menu_main")]
            ])

        elif data == "redir_list":
            if not phone:
                await event.answer("❌ Conecte uma conta primeiro!", alert=True)
                return
            redirections = storage.get_redirections(phone)
            
            if not redirections:
                await event.edit("⚠️ **Nenhum repasse encontrado.**\nCrie um novo para começar.", 
                               buttons=[[Button.inline("➕ Criar Agora", b"redir_add")], [Button.inline("🔙 Voltar", b"menu_redir")]])
                return
            
            # --- ORDENAÇÃO DE REPASSES ---
            settings = teleshare.session_storage.get_bot_settings(phone)
            sort_mode = settings.get('redir_sort', 'newest')
            
            # Convertemos para lista de tuplas (key, value)
            items = list(redirections.items())
            
            if sort_mode == 'alpha':
                items.sort(key=lambda x: x[0].lower())
            elif sort_mode == 'newest':
                # Assumindo que o dicionário mantém ordem de inserção (Py 3.7+), invertemos
                items = list(reversed(items))
            elif sort_mode == 'oldest':
                # Mantém a ordem original
                pass
            
            btns = []
            for rid, config in items:
                status_icon = "🟢" if config.get("active", True) else "🔴"
                btns.append([Button.inline(f"{status_icon} {rid}", f"manage_redir:{rid}".encode())])
            btns.append([Button.inline("🔙 Voltar", b"menu_redir")])
            
            await event.edit(f"📋 **Seus Repasses**\n⚡ Ordenação: **{sort_mode.capitalize()}**\nClique para gerenciar:", buttons=btns)

        elif data == "redir_add":
            if not phone:
                await event.answer("❌ Conecte uma conta primeiro!", alert=True)
                return
            user_states[user_id] = {"state": "waiting_redir_name", "phone": phone}
            await event.edit("🆕 **Novo Repasse**\n\nDigite o **NOME** para identificar este sistema (Ex: `VIP_Futebol`, `Canal_Noticias`):", 
                           buttons=get_back_button(b"menu_redir"))

        elif data.startswith("manage_redir:"):
            rid = data.split(":")[1]
            config = storage.get_redirection(phone, rid)
            if not config:
                await event.answer("Repasse não encontrado.", alert=True)
                await callback_handler(events.CallbackQuery(event.original_update, data=b"redir_list"))
                return

            status = "Ativo ✅" if config.get("active", True) else "Parado ⏸️"
            src_count = len(config.get("sources", []))
            dst_count = len(config.get("destinations", []))
            
            msg = (f"⚙️ **Gerenciando:** `{rid}`\n"
                   f"📊 **Status:** {status}\n"
                   f"🔌 **Fontes:** {src_count} | **Destinos:** {dst_count}\n\n"
                   "Escolha uma configuração:")
            
            btns = [
                [Button.inline("🔌 Editar Fontes/Destinos", f"edit_io:{rid}".encode())],
                [Button.inline("⏯️ Ativar/Desativar", f"toggle_redir:{rid}".encode()), Button.inline("🗑️ Excluir", f"del_redir_conf:{rid}".encode())],
                [Button.inline("🎯 Filtros", f"conf_filters:{rid}".encode()), Button.inline("📝 Transformações", f"conf_trans:{rid}".encode())],
                [Button.inline("⚪ Whitelist", f"conf_white:{rid}".encode()), Button.inline("⚫ Blacklist", f"conf_black:{rid}".encode())],
                [Button.inline("🖼️ Marca d'água", f"conf_water:{rid}".encode())],
                [Button.inline("🔙 Voltar para Lista", b"redir_list")]
            ]
            await event.edit(msg, buttons=btns)

        # Ações do Repasse
        elif data.startswith("toggle_redir:"):
            rid = data.split(":")[1]
            current = storage.get_redirection(phone, rid).get("active", True)
            storage.set_redirection_active(phone, rid, not current)
            
            # Refresh Manual
            config = storage.get_redirection(phone, rid)
            if config:
                status = "Ativo ✅" if config.get("active", True) else "Parado ⏸️"
                src_count = len(config.get("sources", []))
                dst_count = len(config.get("destinations", []))
                msg = (f"⚙️ **Gerenciando:** `{rid}`\n"
                        f"📊 **Status:** {status}\n"
                        f"🔌 **Fontes:** {src_count} | **Destinos:** {dst_count}\n\n"
                        "Escolha uma configuração:")
                btns = [
                    [Button.inline("🔌 Editar Fontes/Destinos", f"edit_io:{rid}".encode())],
                    [Button.inline("⏯️ Ativar/Desativar", f"toggle_redir:{rid}".encode()), Button.inline("🗑️ Excluir", f"del_redir_conf:{rid}".encode())],
                    [Button.inline("🎯 Filtros", f"conf_filters:{rid}".encode()), Button.inline("📝 Transformações", f"conf_trans:{rid}".encode())],
                    [Button.inline("⚪ Whitelist", f"conf_white:{rid}".encode()), Button.inline("⚫ Blacklist", f"conf_black:{rid}".encode())],
                    [Button.inline("🖼️ Marca d'água", f"conf_water:{rid}".encode())],
                    [Button.inline("🔙 Voltar para Lista", b"redir_list")]
                ]
                await event.edit(msg, buttons=btns)
            else:
                await event.answer("Erro: Configuração não encontrada.", alert=True)

        elif data.startswith("del_redir_conf:"):
            rid = data.split(":")[1]
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            count_linked = sum(1 for m in scheduled if rid in m['redirection_ids'])
            warning_extra = ""
            if count_linked > 0:
                warning_extra = f"\n\n⚠️ **ATENÇÃO:** Existem **{count_linked}** mensagens agendadas para este sistema. Ao continuar, elas serão **EXCLUÍDAS PERMANENTEMENTE**!"

            await event.edit(f"⚠️ **Tem certeza que deseja apagar o repasse `{rid}`?**\nIsso não pode ser desfeito.{warning_extra}", 
                           buttons=[[Button.inline("🗑️ Sim, Apagar Tudo", f"del_redir_do:{rid}".encode())], [Button.inline("🔙 Cancelar", f"manage_redir:{rid}".encode())]])

        elif data.startswith("del_redir_do:"):
            rid = data.split(":")[1]
            teleshare.session_storage.delete_scheduled_messages_by_redirection_id(phone, rid)
            storage.remove_redirection(phone, rid)
            await event.answer("✅ Sistema removido com sucesso!", alert=False)
            
            redirections = storage.get_redirections(phone)
            if not redirections:
                await event.edit("⚠️ **Nenhum repasse encontrado.**\nCrie um novo para começar.", 
                               buttons=[[Button.inline("➕ Criar Agora", b"redir_add")], [Button.inline("🔙 Voltar", b"menu_redir")]])
            else:
                btns = []
                for r_id, config in redirections.items():
                    status_icon = "🟢" if config.get("active", True) else "🔴"
                    btns.append([Button.inline(f"{status_icon} {r_id}", f"manage_redir:{r_id}".encode())])
                btns.append([Button.inline("🔙 Voltar", b"menu_redir")])
                await event.edit("📋 **Seus Sistemas de Repasse:**\nClique em um para gerenciar:", buttons=btns)

        elif data.startswith("edit_io:"):
            rid = data.split(":")[1]
            config = storage.get_redirection(phone, rid)
            user_states[user_id] = {"state": "waiting_sources_destinations", "redirection_id": rid, "phone": phone, "is_edit": True}
            msg = (f"✏️ **Editando Fontes e Destinos de `{rid}`**\n\n"
                   f"**Atuais Fontes:** `{', '.join(config['sources'])}`\n"
                   f"**Atuais Destinos:** `{', '.join(config['destinations'])}`\n\n"
                   "Envie a nova configuração no formato:\n"
                   "`FONTE1,FONTE2 - DESTINO1,DESTINO2`\n\n"
                   "Dica: Use `/chats` para ver os IDs.")
            await event.edit(msg, buttons=get_back_button(f"manage_redir:{rid}".encode()))

        # --- FILTROS (TOGGLE) ---
        elif data.startswith("conf_filters:"):
            rid = data.split(":")[1]
            redir = storage.get_redirection(phone, rid)
            filters = redir.get("filters", {})
            types_map = {
                "text": "Texto", "photo": "Fotos", "video": "Vídeos", "audio": "Áudios",
                "document": "Docs", "sticker": "Stickers", "voice": "Voz", "forward": "Encam.", "reply": "Resp."
            }
            
            btns = []
            row = []
            for i, (k, label) in enumerate(types_map.items()):
                status = "🚫" if filters.get(k, False) else "✅"
                row.append(Button.inline(f"{status} {label}", f"tog_filt:{rid}:{k}".encode()))
                if len(row) == 2:
                    btns.append(row)
                    row = []
            if row: btns.append(row)
            btns.append([Button.inline("🔙 Voltar", f"manage_redir:{rid}".encode())])
            
            await event.edit(f"🎯 **Filtros de Mensagem: {rid}**\n\n✅ = Permitido (Passa)\n🚫 = Ignorado (Não passa)\n\nClique para alterar:", buttons=btns)

        elif data.startswith("tog_filt:"):
            _, rid, ftype = data.split(":")
            redir = storage.get_redirection(phone, rid)
            filters = redir.get("filters", {}).copy()
            filters[ftype] = not filters.get(ftype, False)
            storage.update_redirection_filters(phone, rid, filters)
            
            redir = storage.get_redirection(phone, rid)
            filters = redir.get("filters", {})
            types_map = {
                "text": "Texto", "photo": "Fotos", "video": "Vídeos", "audio": "Áudios",
                "document": "Docs", "sticker": "Stickers", "voice": "Voz", "forward": "Encam.", "reply": "Resp."
            }
            
            btns = []
            row = []
            for i, (k, label) in enumerate(types_map.items()):
                status = "🚫" if filters.get(k, False) else "✅"
                row.append(Button.inline(f"{status} {label}", f"tog_filt:{rid}:{k}".encode()))
                if len(row) == 2:
                    btns.append(row)
                    row = []
            if row: btns.append(row)
            btns.append([Button.inline("🔙 Voltar", f"manage_redir:{rid}".encode())])
            
            await event.edit(f"🎯 **Filtros de Mensagem: {rid}**\n\n✅ = Permitido (Passa)\n🚫 = Ignorado (Não passa)\n\nClique para alterar:", buttons=btns)

        # --- CONFIGURAÇÕES DE TEXTO (STATES) ---
        elif data.startswith("conf_trans:"):
            rid = data.split(":")[1]
            user_states[user_id] = {"state": "configuring_transforms", "redirection_id": rid, "phone": phone, "transformations": storage.get_redirection(phone, rid).get("transformations", {}).get("text", {})}
            await event.edit(f"📝 **Transformações de Texto ({rid})**\n\nEnvie:\n1. `velho -> novo` para substituir.\n2. `formato [[Message.Text]]` para moldar.\n3. `/clear` para limpar.", 
                           buttons=get_back_button(f"manage_redir:{rid}".encode()))

        elif data.startswith("conf_white:"):
            rid = data.split(":")[1]
            wl = storage.get_redirection(phone, rid).get("whitelist", [])
            user_states[user_id] = {"state": "configuring_whitelist", "redirection_id": rid, "phone": phone, "whitelist": wl}
            await event.edit(f"⚪ **Whitelist ({rid})**\nAtuais: {len(wl)}\n\nEnvie palavras permitidas (uma por linha) e finalize com `/done`. Envie `/clear` para limpar.", 
                           buttons=get_back_button(f"manage_redir:{rid}".encode()))

        elif data.startswith("conf_black:"):
            rid = data.split(":")[1]
            bl = storage.get_redirection(phone, rid).get("blacklist", [])
            user_states[user_id] = {"state": "configuring_blacklist", "redirection_id": rid, "phone": phone, "blacklist": bl}
            await event.edit(f"⚫ **Blacklist ({rid})**\nAtuais: {len(bl)}\n\nEnvie palavras proibidas (uma por linha) e finalize com `/done`. Envie `/clear` para limpar.", 
                           buttons=get_back_button(f"manage_redir:{rid}".encode()))

        elif data.startswith("conf_water:"):
            rid = data.split(":")[1]
            wm = storage.get_redirection(phone, rid).get("transformations", {}).get("watermark", "Nenhuma")
            user_states[user_id] = {"state": "configuring_watermark", "redirection_id": rid, "phone": phone}
            await event.edit(f"🖼️ **Marca d'água ({rid})**\nAtual: `{wm}`\n\nEnvie o texto da marca d'água ou `/clear` para remover.", 
                           buttons=get_back_button(f"manage_redir:{rid}".encode()))

        # --- GERENCIAMENTO DE AGENDAMENTOS ---
        elif data == "menu_sched":
            await event.edit("📅 **Menu de Agendamentos**\n\nGerencie suas mensagens automáticas:", buttons=[
                [Button.inline("📂 Listar por Sistema", b"sched_list")],
                [Button.inline("➕ Novo Agendamento", b"sched_add")],
                [Button.inline("🗑️ Excluir Vários", b"sched_bulk_del")],
                [Button.inline("🔙 Voltar ao Menu", b"menu_main")]
            ])

        # --- LISTAR SISTEMAS (PASTAS) ---
        elif data == "sched_list":
            if not phone: return
            
            # Carrega TODAS as mensagens (ativas e inativas)
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            
            if not scheduled:
                try:
                    await event.edit(
                        "📭 **Nenhum agendamento (ativo ou inativo).**", 
                        buttons=[[Button.inline("➕ Criar Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_sched")]]
                    )
                except MessageNotModifiedError:
                    try: await event.answer()
                    except: pass
                except QueryIdInvalidError:
                    pass
                return
            
            groups = {}
            for msg in scheduled:
                for rid in msg['redirection_ids']:
                    if rid not in groups: groups[rid] = []
                    groups[rid].append(msg)
            
            # Ordena as pastas alfabeticamente
            sorted_rids = sorted(groups.keys())

            btns = []
            for rid in sorted_rids:
                msgs = groups[rid]
                # Conta quantos ativos tem na pasta para mostrar no botão (opcional, mas útil)
                active_count = sum(1 for m in msgs if m['active'])
                icon = "🟢" if active_count > 0 else "⏸️"
                
                btns.append([Button.inline(f"{icon} {rid} ({len(msgs)})", f"sched_group:{rid}".encode())])
            
            btns.append([Button.inline("🔙 Voltar", b"menu_sched")])
            
            try:
                await event.edit("📅 **Selecione um Sistema para ver os agendamentos:**", buttons=btns)
            except MessageNotModifiedError:
                # Se a lista não mudou, apenas para a rodinha de carregamento
                try: await event.answer()
                except: pass
            except QueryIdInvalidError:
                pass

        # --- VISUALIZAR PASTA (LISTA) ---
        elif data.startswith("sched_group:"):
            try:
                target_rid = data.split(":")[1]
                # USANDO A FUNÇÃO AUXILIAR (que já blindamos anteriormente)
                await render_group_view(event, phone, target_rid)
            except Exception as e:
                logger.error(f"Erro em sched_group: {e}")
                try: await event.answer("Erro ao abrir pasta.")
                except: pass

        # --- AÇÃO EM MASSA: ATIVAR/DESATIVAR GRUPO ---
        elif data.startswith("set_group_active:"):
            try:
                _, target_rid, state_val = data.split(":")
                active = (state_val == "1")
                
                count = teleshare.session_storage.set_scheduled_messages_active_by_redirection_id(phone, target_rid, active)
                
                action_name = "ativadas" if active else "pausadas"
                
                # Tenta enviar o alerta (pop-up)
                try:
                    await event.answer(f"✅ {count} mensagens {action_name}!", alert=False)
                except QueryIdInvalidError:
                    pass # Se o clique expirou, ignora o alerta, mas continua a atualização da tela

                # USANDO A FUNÇÃO AUXILIAR PARA ATUALIZAR A TELA
                await render_group_view(event, phone, target_rid)
                
            except Exception as e:
                logger.error(f"Erro em set_group_active: {e}")

        # --- AÇÃO EM MASSA: EXCLUSÃO POR STATUS (CONFIRMAÇÃO) ---
        elif data.startswith("del_status_conf:"):
            parts = data.split(":")
            target_rid = parts[1]
            state_val = parts[2]
            active = (state_val == "1")
            status_str = "ATIVAS" if active else "PAUSADAS"
            
            # Conta apenas para exibir no alerta
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            count = sum(1 for m in scheduled if target_rid in m['redirection_ids'] and m['active'] == active)
            
            await event.edit(
                f"⚠️ **ATENÇÃO!**\n\n"
                f"Você deseja excluir permanentemente **APENAS as {count} mensagens {status_str}** de `{target_rid}`?\n"
                "As outras mensagens serão mantidas.",
                buttons=[
                    [Button.inline(f"🗑️ Sim, Excluir {status_str}", f"del_status_do:{target_rid}:{state_val}".encode())],
                    [Button.inline("🔙 Cancelar", f"sched_group:{target_rid}".encode())]
                ]
            )

        # --- AÇÃO EM MASSA: EXCLUSÃO POR STATUS (EXECUÇÃO) ---
        elif data.startswith("del_status_do:"):
            parts = data.split(":")
            target_rid = parts[1]
            state_val = parts[2]
            active = (state_val == "1")
            
            # 1. Executa no banco
            affected = teleshare.session_storage.delete_scheduled_messages_by_redirection_and_status(phone, target_rid, active)
            
            # 2. Feedback
            status_str = "ativas" if active else "pausadas"
            await event.answer(f"✅ {affected} mensagens {status_str} removidas!", alert=False)
            
            # 3. USANDO A FUNÇÃO AUXILIAR (CORRIGE O BUG DE RECURSÃO)
            await render_group_view(event, phone, target_rid)

        # --- CONFIRMAÇÃO DE EXCLUSÃO DE GRUPO ---
        elif data.startswith("del_group_conf:"):
            target_rid = data.split(":")[1]
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            count = sum(1 for m in scheduled if target_rid in m['redirection_ids'])
            
            await event.edit(
                f"⚠️ **ATENÇÃO!**\n\n"
                f"Você está prestes a **EXCLUIR PERMANENTEMENTE {count}** mensagens agendadas para `{target_rid}`.\n\n"
                "Tem certeza?",
                buttons=[
                    [Button.inline("🗑️ Sim, Excluir Tudo", f"del_group_do:{target_rid}".encode())],
                    [Button.inline("🔙 Cancelar", f"sched_group:{target_rid}".encode())]
                ]
            )

        # --- EXECUÇÃO DE EXCLUSÃO DE GRUPO ---
        elif data.startswith("del_group_do:"):
            target_rid = data.split(":")[1]
            teleshare.session_storage.delete_scheduled_messages_by_redirection_id(phone, target_rid)
            await event.answer("✅ Mensagens removidas!", alert=False)
            
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            if not scheduled:
                await event.edit("📭 **Nenhum agendamento (ativo ou inativo).**", 
                               buttons=[[Button.inline("➕ Criar Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_sched")]])
            else:
                groups = {}
                for msg in scheduled:
                    for rid in msg['redirection_ids']:
                        if rid not in groups: groups[rid] = []
                        groups[rid].append(msg)
                btns = []
                for rid, msgs in groups.items():
                    btns.append([Button.inline(f"📂 {rid} ({len(msgs)})", f"sched_group:{rid}".encode())])
                btns.append([Button.inline("🔙 Voltar", b"menu_sched")])
                await event.edit("📅 **Selecione um Sistema para ver os agendamentos:**", buttons=btns)

        # --- VISUALIZAR MENSAGEM (DETALHE) ---
        elif data.startswith("manage_sched:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            if not target:
                await event.answer("Agendamento não existe mais.", alert=True)
                await callback_handler(events.CallbackQuery(event.original_update, data=b"sched_list"))
                return

            status_str = "🟢 Ativo" if target['active'] else "⏸️ Pausado"
            time_label = format_schedule_label(target, for_detail=True)
            
            full_text = target['message_data'].get('text', '')
            if not full_text: full_text = "(Apenas Mídia)"
            
            # --- ATUALIZAÇÃO VISUAL: MOSTRAR DETALHES DOS BACKUPS ---
            backups = target['message_data'].get('backups', {})
            backup_status = ""
            if backups:
                backup_status = "\n🛡️ **Reservas Ativas:**\n"
                for orig, bkp in backups.items():
                     backup_status += f"- `{orig}` ➔ `{bkp}`\n"

            txt = (f"📅 **Agendamento ID {sid}**\n\n"
                   f"📊 **Status:** {status_str}\n"
                   f"🏷️ **Tipo:** {target['schedule_type'].capitalize()}\n"
                   f"⏰ **Horário:** {time_label}\n"
                   f"🔗 **Sistemas:** `{', '.join(target['redirection_ids'])}`\n"
                   f"{backup_status}\n"
                   f"📝 **Conteúdo (Visualização Crua):**\n`{full_text}`\n\n"
                   "💡 **Dica:** A visualização acima remove formatações. "
                   "Para copiar mantendo **negrito, itálico, links e emojis premium**, "
                   "clique em **'📥 Resgatar Mensagem Original'** abaixo para receber em suas **Mensagens Salvas**.")

            toggle_btn_text = "⛔ Pausar" if target['active'] else "✅ Ativar"

            btns = [
                [Button.inline("📥 Resgatar Mensagem Original", f"preview_sched:{sid}".encode())],
                [Button.inline(toggle_btn_text, f"toggle_sched:{sid}".encode())],
                [Button.inline("📝 Editar (Menu)", f"sched_edit_menu:{sid}".encode())],
                [Button.inline("🗑️ Remover (Permanente)", f"sched_del_conf:{sid}".encode())],
                [Button.inline("🔙 Voltar", f"sched_group:{target['redirection_ids'][0]}".encode())]
            ]
            await event.edit(txt, buttons=btns)

        elif data.startswith("preview_sched:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.answer("Mensagem não encontrada.", alert=True)
                return

            try:
                userbot = teleshare.clients.get(phone)
                if not userbot:
                    await event.answer("Cliente desconectado.", alert=True)
                    return

                await event.answer("Enviando original para Mensagens Salvas...")
                
                msg_data = target['message_data']
                text = msg_data.get('text', '')
                entities = deserialize_entities(msg_data.get('entities', []))
                
                await userbot.send_message('me', text, formatting_entities=entities, link_preview=False)
                
            except Exception as e:
                logger.error(f"Erro ao enviar preview: {e}")
                await event.answer(f"Erro ao enviar preview: {e}", alert=True)

        elif data.startswith("toggle_sched:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if target:
                new_state = not target['active']
                teleshare.session_storage.set_scheduled_message_active(sid, new_state)
                
                target['active'] = new_state
                status_str = "🟢 Ativo" if target['active'] else "⏸️ Pausado"
                time_label = format_schedule_label(target, for_detail=True)
                
                full_text = target['message_data'].get('text', '')
                if not full_text: full_text = "(Apenas Mídia)"
                
                # --- ATUALIZAÇÃO VISUAL NO TOGGLE TAMBÉM ---
                backups = target['message_data'].get('backups', {})
                backup_status = ""
                if backups:
                    backup_status = "\n🛡️ **Reservas Ativas:**\n"
                    for orig, bkp in backups.items():
                         backup_status += f"- `{orig}` ➔ `{bkp}`\n"

                txt = (f"📅 **Agendamento ID {sid}**\n\n"
                       f"📊 **Status:** {status_str}\n"
                       f"🏷️ **Tipo:** {target['schedule_type'].capitalize()}\n"
                       f"⏰ **Horário:** {time_label}\n"
                       f"🔗 **Sistemas:** `{', '.join(target['redirection_ids'])}`\n"
                       f"{backup_status}\n"
                       f"📝 **Conteúdo (Visualização Crua):**\n`{full_text}`\n\n"
                       "💡 **Dica:** A visualização acima remove formatações. "
                       "Para copiar mantendo **negrito, itálico, links e emojis premium**, "
                       "clique em **'📥 Resgatar Mensagem Original'** abaixo para receber em suas **Mensagens Salvas**.")

                toggle_btn_text = "⛔ Pausar" if target['active'] else "✅ Ativar"

                btns = [
                    [Button.inline("📥 Resgatar Mensagem Original", f"preview_sched:{sid}".encode())],
                    [Button.inline(toggle_btn_text, f"toggle_sched:{sid}".encode())],
                    [Button.inline("📝 Editar (Menu)", f"sched_edit_menu:{sid}".encode())],
                    [Button.inline("🗑️ Remover (Permanente)", f"sched_del_conf:{sid}".encode())],
                    [Button.inline("🔙 Voltar", f"sched_group:{target['redirection_ids'][0]}".encode())]
                ]
                
                await event.answer(f"Status alterado para: {'Ativo' if new_state else 'Pausado'}")
                await event.edit(txt, buttons=btns)
            else:
                await event.answer("Erro ao encontrar mensagem.", alert=True)

        elif data.startswith("sched_edit_menu:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            btns_menu = [
                [Button.inline("✏️ Apenas Texto", f"sched_edit_text:{sid}".encode())],
                [Button.inline("🖼️ Apenas Mídia", f"sched_edit_media:{sid}".encode())]
            ]
            
            links = get_unique_links(target['message_data']) if target else []
            if links:
                btns_menu.append([Button.inline(f"🔗 Editar Links ({len(links)})", f"sched_link_list:{sid}".encode())])
            
            # --- BOTÃO NOVO: GERENCIAR RESERVAS ---
            btns_menu.append([Button.inline("🛡️ Gerenciar Reservas", f"sched_bkp_list:{sid}".encode())])

            btns_menu.append([Button.inline("🔄 Substituir Tudo (Texto + Mídia)", f"sched_edit_all:{sid}".encode())])
            btns_menu.append([Button.inline("⏰ Alterar Horário", f"sched_edit_time:{sid}".encode())])
            btns_menu.append([Button.inline("🔙 Voltar", f"manage_sched:{sid}".encode())])

            await event.edit(
                f"📝 **O que deseja editar no agendamento {sid}?**\n\n"
                "Escolha uma opção:",
                buttons=btns_menu
            )

        # --- MENU DE SELEÇÃO DE LINK ORIGINAL PARA RESERVA ---
        elif data.startswith("sched_bkp_list:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.answer("Erro ao carregar.", alert=True)
                return

            links = get_unique_links(target['message_data'])
            
            if not links:
                 await event.answer("⚠️ Nenhum link encontrado nesta mensagem para criar reservas.", alert=True)
                 return

            current_backups = target['message_data'].get('backups', {})
            btns = []
            
            for i, link in enumerate(links):
                # Normaliza para checar se tem backup
                check_link = link
                if not check_link.startswith('http'): check_link = 'https://' + check_link
                
                status = "🟢" if check_link in current_backups else "⚪"
                
                label = link if len(link) < 25 else link[:22] + "..."
                btns.append([Button.inline(f"{status} {label}", f"sched_sel_bkp:{sid}:{i}".encode())])
                
            btns.append([Button.inline("🔙 Voltar", f"sched_edit_menu:{sid}".encode())])
            
            await event.edit(
                "🛡️ **Gerenciar Reservas**\n\n"
                "Selecione um link original abaixo para **Adicionar** ou **Editar** sua reserva:\n"
                "(🟢 = Possui reserva | ⚪ = Sem reserva)", 
                buttons=btns
            )

        # --- CALLBACK: LINK ORIGINAL SELECIONADO PARA RESERVA ---
        elif data.startswith("sched_sel_bkp:"):
            parts = data.split(":")
            sid = int(parts[1])
            link_idx = int(parts[2])
            
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.answer("Erro.", alert=True)
                return
            
            links = get_unique_links(target['message_data'])
            if link_idx >= len(links):
                await event.answer("Link não encontrado.", alert=True)
                return
                
            selected_orig_link = links[link_idx]
            
            # Normaliza para buscar valor atual
            check_key = selected_orig_link
            if not check_key.startswith('http'): check_key = 'https://' + check_key
            
            current_val = target['message_data'].get('backups', {}).get(check_key, "Nenhum")
            
            user_states[user_id] = {
                "state": "waiting_sched_new_backup_value", 
                "phone": phone, 
                "teleshare": teleshare, 
                "edit_id": sid,
                "original_link": selected_orig_link
            }
            
            await event.edit(
                f"🛡️ **Configurar Reserva**\n\n"
                f"🔗 **Original:** `{selected_orig_link}`\n"
                f"🛡️ **Reserva Atual:** `{current_val}`\n\n"
                "Envie agora o **NOVO LINK RESERVA** (ex: `t.me/reserva`).\n"
                "Envie `/delete` para remover a reserva deste link.\n"
                "Envie `/cancel` para cancelar.",
                buttons=get_back_button(f"sched_bkp_list:{sid}".encode())
            )

        elif data.startswith("sched_link_list:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.answer("Erro ao carregar.", alert=True)
                return

            links = get_unique_links(target['message_data'])
            btns = []
            
            for i, link in enumerate(links):
                label = link if len(link) < 30 else link[:27] + "..."
                btns.append([Button.inline(f"🔗 {label}", f"sched_sel_link:{sid}:{i}".encode())])
                
            btns.append([Button.inline("🔙 Voltar", f"sched_edit_menu:{sid}".encode())])
            
            await event.edit("🔗 **Selecione qual link deseja alterar:**", buttons=btns)

        elif data.startswith("sched_sel_link:"):
            parts = data.split(":")
            sid = int(parts[1])
            link_idx = int(parts[2])
            
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            if not target:
                await event.answer("Erro.", alert=True)
                return
            
            links = get_unique_links(target['message_data'])
            if link_idx >= len(links):
                await event.answer("Link não encontrado.", alert=True)
                return
                
            selected_link = links[link_idx]
            user_states[user_id] = {
                "state": "waiting_sched_new_link", 
                "phone": phone, 
                "teleshare": teleshare, 
                "edit_id": sid,
                "old_link_value": selected_link
            }
            
            await event.edit(
                f"🔗 **Alterando Link**\n\n"
                f"Atual: `{selected_link}`\n\n"
                "Envie o **NOVO** link abaixo.\n"
                "Todas as ocorrências deste link específico serão substituídas.",
                buttons=get_back_button(f"sched_link_list:{sid}".encode())
            )

        elif data.startswith("sched_edit_text:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_text", "phone": phone, "teleshare": teleshare, "edit_id": sid}
            await event.edit(f"📝 **Editando Texto do ID {sid}**\n\nEnvie o novo texto (suporta emojis e formatação).\n\nUse `/cancel` para cancelar.", buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))

        elif data.startswith("sched_edit_media:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_media_only", "phone": phone, "teleshare": teleshare, "edit_id": sid, "new_media": []}
            await event.edit(f"🖼️ **Editando Mídia do ID {sid}**\n\nEnvie as novas fotos/vídeos. O texto antigo será mantido.\n\nEnvie `/done` quando terminar de enviar as mídias.", buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))

        elif data.startswith("sched_edit_time:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_time", "phone": phone, "teleshare": teleshare, "edit_id": sid}
            await event.edit(
                f"⏰ **Alterando Horário do ID {sid}**\n\n"
                "Envie o novo horário no formato:\n"
                "- `daily 16:00`\n"
                "- `once 25/12/2025 10:00`\n\n"
                "Use `/cancel` para cancelar.", 
                buttons=get_back_button(f"sched_edit_menu:{sid}".encode())
            )

        elif data.startswith("sched_edit_all:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {
                "state": "waiting_schedule_edit_media",
                "phone": phone,
                "teleshare": teleshare,
                "edit_id": sid,
                "message_data": {"text": "", "media": [], "buttons": [], "entities": []}
            }
            await event.edit(f"🔄 **Substituindo Agendamento {sid}**\n\nEnvie a NOVA mensagem completa (Texto + Mídia).\nEnvie `/done` para salvar.", 
                           buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))

        elif data.startswith("sched_del_conf:"):
            sid = int(data.split(":")[1])
            await event.edit(f"⚠️ **Excluir permanentemente o agendamento {sid}?**", 
                           buttons=[[Button.inline("🗑️ Sim, Excluir", f"sched_do_del:{sid}".encode())], [Button.inline("🔙 Cancelar", f"manage_sched:{sid}".encode())]])

        elif data.startswith("sched_do_del:"):
            sid = int(data.split(":")[1])
            teleshare.session_storage.delete_scheduled_message(sid)
            
            await event.answer("✅ Agendamento excluído!", alert=False)
            
            scheduled = teleshare.session_storage.get_scheduled_messages(phone, active_only=False)
            
            if not scheduled:
                await event.edit("📭 **Nenhum agendamento (ativo ou inativo).**", 
                               buttons=[[Button.inline("➕ Criar Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_sched")]])
            else:
                groups = {}
                for msg in scheduled:
                    for rid in msg['redirection_ids']:
                        if rid not in groups: groups[rid] = []
                        groups[rid].append(msg)
                
                btns = []
                for rid, msgs in groups.items():
                    btns.append([Button.inline(f"📂 {rid} ({len(msgs)})", f"sched_group:{rid}".encode())])
                
                btns.append([Button.inline("🔙 Voltar", b"menu_sched")])
                await event.edit("🗑️ **Agendamento apagado.**\n\nSelecione um Sistema para continuar:", buttons=btns)

        elif data == "sched_add":
            if not phone: return
            redirs = storage.get_redirections(phone)
            if not redirs:
                await event.answer("Crie um repasse primeiro!", alert=True)
                return
            
            user_states[user_id] = {"state": "waiting_schedule_redirections", "phone": phone, "teleshare": teleshare}
            await event.edit(f"📅 **Novo Agendamento**\n\nSistemas disponíveis: `{', '.join(redirs.keys())}`\n\nEnvie os nomes dos sistemas que receberão a mensagem, separados por vírgula:", 
                           buttons=get_back_button(b"menu_sched"))
        
        elif data == "sched_bulk_del":
             user_states[user_id] = {"state": "waiting_bulk_del_sched", "phone": phone, "teleshare": teleshare}
             await event.edit("🗑️ **Exclusão em Massa**\n\nEnvie os IDs dos agendamentos que deseja excluir, separados por vírgula.\nExemplo: `10, 15, 22`\n\nEnvie `/cancel` para cancelar.", buttons=get_back_button(b"menu_sched"))

        # --- OUTROS MENUS ---
        elif data == "menu_chats":
            await event.delete()
            await chats_command(event)

        elif data == "menu_config":
            await event.delete()
            await config_command(event)

        elif data == "menu_backup":
            await event.answer("Iniciando backup... Aguarde.")
            await backup_command(event)

        elif data == "menu_help":
            await event.delete()
            await help_command(event)

    # -------------------------------------------------------------------------
    # 2. PROCESSADOR DE ESTADOS (MENSAGENS DE TEXTO)
    # -------------------------------------------------------------------------
    @client.on(events.NewMessage)
    async def process_state_messages(event):
        user_id = event.sender_id
        if user_id not in user_states:
            return
        state = user_states[user_id]
        message = event.message.text

        # --- FLUXO DE CONEXÃO ---
        if state["state"] == "waiting_phone":
            phone = validate_phone_number(message)
            if phone:
                try:
                    result = await state["teleshare"].start_client(phone)
                    if result is True:
                        await event.respond(f"✅ Conexão bem-sucedida para {phone}!", buttons=get_main_menu())
                        del user_states[user_id]
                    elif isinstance(result, Exception):
                        await event.respond(f"❌ Erro ao conectar {phone}:\n`{result}`", buttons=get_back_button(b"menu_connect"))
                    elif result:
                        await event.respond(f"📩 Um código foi enviado para {phone}.\nEnvie aqui com o prefixo 'aa' (Ex: `aa12345`).", buttons=get_back_button(b"menu_connect"))
                        user_states[user_id] = {"state": "waiting_auth", "teleshare": state["teleshare"], "client": result, "phone": phone, "attempts": 0}
                    else:
                        await event.respond(f"❌ Erro desconhecido ao conectar {phone}.", buttons=get_back_button(b"menu_connect"))
                except Exception as e:
                    await event.respond(f"❌ Erro crítico: {e}", buttons=get_back_button(b"menu_main"))
            else:
                await event.respond("❌ Número inválido.", buttons=get_back_button(b"menu_connect"))
            return

        if state["state"] == "waiting_auth":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond("❌ Máximo de tentativas.", buttons=get_main_menu())
                    await state["client"].disconnect()
                    del user_states[user_id]
                    return
                code = message.strip()
                if code.lower().startswith("aa"): code = code[2:]
                await state["client"].sign_in(state["phone"], code)

                session_string = state["client"].session.save()
                state["teleshare"].session_storage.save_session(state["phone"], session_string)

                # IMPORTAÇÃO LOCAL PARA EVITAR CICLO
                from handlers.messages import setup_message_handlers
                await setup_message_handlers(state["client"], storage, bot_client=state["teleshare"].bot_client)

                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Sucesso! {state['phone']} conectado.", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if isinstance(e, SessionPasswordNeededError):
                    await event.respond("🔐 Envie a senha 2FA (com prefixo 'aa'):")
                    user_states[user_id]["state"] = "waiting_2fa"
                    return
                await event.respond(f"❌ Erro: {str(e)}", buttons=get_back_button(b"menu_connect"))
            return

        if state["state"] == "waiting_2fa":
            try:
                password = message.strip()
                if password.lower().startswith("aa"): password = password[2:]
                await state["client"].sign_in(password=password)

                session_string = state["client"].session.save()
                state["teleshare"].session_storage.save_session(state["phone"], session_string)

                # IMPORTAÇÃO LOCAL PARA EVITAR CICLO
                from handlers.messages import setup_message_handlers
                await setup_message_handlers(state["client"], storage, bot_client=state["teleshare"].bot_client)

                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Conectado!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Erro: {str(e)}", buttons=get_back_button(b"menu_connect"))
            return

        # --- CRIAÇÃO DE REPASSES ---
        if state["state"] == "waiting_redir_name":
            user_states[user_id].update({"state": "waiting_sources_destinations", "redirection_id": message, "is_edit": False})
            await event.respond(f"🆕 Criando Repasse: `{message}`\nAgora envie as IDs de Fonte e Destino **(sem o sinal de menos)**:\n`FONTE1,FONTE2 - DESTINO1,DESTINO2`", buttons=get_back_button(b"menu_redir"))
            return

        if state["state"] == "waiting_sources_destinations":
            if message.startswith('/'): return
            try:
                parts = message.split('-')
                if len(parts) != 2: raise ValueError("Formato inválido. Use FONTE - DESTINO")
                sources = [s.strip() for s in parts[0].split(',')]
                destinations = [d.strip() for d in parts[1].split(',')]
                c_sources = [f"-{s}" if not s.startswith('-') and s.isdigit() else s for s in sources]
                c_dests = [f"-{d}" if not d.startswith('-') and d.isdigit() else d for d in destinations]
                for s in c_sources:
                    if not s.lstrip('-').isdigit(): raise ValueError(f"ID de fonte inválido: {s}")
                for d in c_dests:
                    if not d.lstrip('-').isdigit(): raise ValueError(f"ID de destino inválido: {d}")
                rid = state["redirection_id"]
                if state.get("is_edit"):
                    storage.update_redirection_channels(state["phone"], rid, c_sources, c_dests)
                    await event.respond(f"✅ Repasse `{rid}` atualizado!", buttons=get_main_menu())
                else:
                    storage.add_redirection(state["phone"], rid, c_sources, c_dests)
                    await event.respond(f"✅ Repasse `{rid}` criado!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Erro: {e}", buttons=get_back_button(b"menu_redir"))
            return

        # --- LISTAS (Simplificado para manter o tamanho) ---
        if state["state"] in ["configuring_whitelist", "configuring_blacklist"]:
            list_type = "whitelist" if state["state"] == "configuring_whitelist" else "blacklist"
            if message.lower() == '/done':
                if list_type == "whitelist": storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"])
                else: storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"])
                await event.respond(f"✅ {list_type.capitalize()} salva.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state[list_type] = []
                await event.respond(f"🗑️ {list_type.capitalize()} limpa.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state[list_type].extend(words)
            await event.respond(f"➕ {len(words)} palavras adicionadas.")
            return

        if state["state"] == "configuring_watermark":
            rid = state["redirection_id"]
            if message.lower() == '/done':
                del user_states[user_id]
                await event.respond("Concluído.", buttons=get_main_menu())
                return
            if message.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], rid)
                t = redirection.get("transformations", {}).copy()
                if "watermark" in t: del t["watermark"]
                storage.update_redirection_transformations(state["phone"], rid, t)
                await event.respond(f"✅ Marca d'água removida.", buttons=get_main_menu())
                del user_states[user_id]
                return
            redirection = storage.get_redirection(state["phone"], rid)
            t = redirection.get("transformations", {}).copy()
            t["watermark"] = message
            storage.update_redirection_transformations(state["phone"], rid, t)
            await event.respond(f"✅ Marca d'água definida.", buttons=get_main_menu())
            del user_states[user_id]
            return

        if state["state"] == "configuring_transforms":
            rid = state["redirection_id"]
            if message.lower() == '/done':
                redirection = storage.get_redirection(state["phone"], rid)
                t = redirection.get("transformations", {}).copy()
                t["text"] = state["transformations"]
                storage.update_redirection_transformations(state["phone"], rid, t)
                await event.respond("✅ Transformações salvas.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], rid)
                t = redirection.get("transformations", {}).copy()
                if "text" in t: del t["text"]
                storage.update_redirection_transformations(state["phone"], rid, t)
                await event.respond("🗑️ Limpo.", buttons=get_main_menu())
                del user_states[user_id]
                return
            try:
                if "→" in message or "->" in message:
                    message = message.replace("->", "→")
                    parts = message.split("→")
                    state["transformations"].setdefault("replacements", []).append((parts[0].strip(), parts[1].strip()))
                    await event.respond(f"➕ Substituição: `{parts[0].strip()}` -> `{parts[1].strip()}`")
                elif message.lower().startswith("formato"):
                    state["transformations"]["format"] = message[7:].strip()
                    await event.respond(f"➕ Formato definido.")
            except: pass
            return

        # --- NOVOS ESTADOS DE EDIÇÃO INDIVIDUAL ---
        if state["state"] == "waiting_sched_edit_text":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            
            phone = state["phone"]
            sid = state["edit_id"]
            scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.respond("Erro: Agendamento não encontrado.")
                del user_states[user_id]
                return

            new_data = target["message_data"].copy()
            new_data["text"] = event.message.raw_text
            
            if event.message.entities:
                serialized_entities = []
                for ent in event.message.entities:
                    ent_dict = {"type": type(ent).__name__, "offset": ent.offset, "length": ent.length}
                    if hasattr(ent, "document_id"): ent_dict["document_id"] = ent.document_id
                    if hasattr(ent, "url"): ent_dict["url"] = ent.url
                    if hasattr(ent, "language"): ent_dict["language"] = ent.language
                    serialized_entities.append(ent_dict)
                new_data["entities"] = serialized_entities
            else:
                new_data["entities"] = []

            state["teleshare"].session_storage.update_scheduled_message_data(sid, new_data)
            
            # Navegação Fluida
            target_rid = target['redirection_ids'][0] if target.get('redirection_ids') else None
            btns = []
            if target_rid:
                btns.append([Button.inline(f"📂 Voltar para {target_rid}", f"sched_group:{target_rid}".encode())])
            btns.append([Button.inline("🤖 Menu Principal", b"menu_main")])

            await event.respond(f"✅ Texto do agendamento {sid} atualizado!", buttons=btns)
            del user_states[user_id]
            return

        if state["state"] == "waiting_sched_edit_media_only":
            sid = state["edit_id"]
            
            if message.lower() == '/done':
                if not state["new_media"]:
                    await event.respond("Nenhuma mídia enviada.", buttons=get_main_menu())
                    del user_states[user_id]
                    return
                
                phone = state["phone"]
                scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
                target = next((s for s in scheduled if s["id"] == sid), None)
                
                if target:
                    new_data = target["message_data"].copy()
                    new_data["media"] = state["new_media"] 
                    state["teleshare"].session_storage.update_scheduled_message_data(sid, new_data)
                    
                    # Navegação Fluida
                    target_rid = target['redirection_ids'][0] if target.get('redirection_ids') else None
                    btns = []
                    if target_rid:
                        btns.append([Button.inline(f"📂 Voltar para {target_rid}", f"sched_group:{target_rid}".encode())])
                    btns.append([Button.inline("🤖 Menu Principal", b"menu_main")])

                    await event.respond(f"✅ Mídia do agendamento {sid} atualizada!", buttons=btns)
                
                del user_states[user_id]
                return

            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                m = await event.respond("⏳ Processando mídia...")
                try:
                    path = await event.message.download_media()
                    attrs = []
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        v_attr = extract_video_metadata(path)
                        if v_attr: attrs.append(v_attr)
                        else: 
                            if getattr(event.message, 'document', None): attrs.extend(event.message.document.attributes)
                    else:
                        if getattr(event.message, 'document', None): attrs.extend(event.message.document.attributes)

                    saved = await userbot.send_file('me', path, attributes=attrs, supports_streaming=True)
                    
                    media_ref = {"type": "cloud_ref", "saved_source_chat": saved.chat_id, "saved_source_id": saved.id}
                    if isinstance(saved.media, types.MessageMediaPhoto):
                        media_ref.update({"media_type": "photo", "id": saved.media.photo.id, "access_hash": saved.media.photo.access_hash, "file_reference": base64.b64encode(saved.media.photo.file_reference).decode()})
                    elif isinstance(saved.media, types.MessageMediaDocument):
                        attr_list = []
                        for a in saved.media.document.attributes:
                            if isinstance(a, types.DocumentAttributeVideo):
                                attr_list.append({"type": "video", "duration": a.duration, "w": a.w, "h": a.h, "supports_streaming": a.supports_streaming})
                            elif isinstance(a, types.DocumentAttributeAudio):
                                attr_list.append({"type": "audio", "duration": a.duration, "title": a.title, "performer": a.performer})
                        media_ref.update({"media_type": "document", "id": saved.media.document.id, "access_hash": saved.media.document.access_hash, "file_reference": base64.b64encode(saved.media.document.file_reference).decode(), "attributes": attr_list})

                    state["new_media"].append(media_ref)
                    count = len(state["new_media"])
                    await m.edit(f"✅ **Mídia {count} adicionada!** Envie mais ou `/done`.")
                    if os.path.exists(path): os.remove(path)
                except Exception as e:
                    await m.edit(f"Erro: {e}")
            return

        if state["state"] == "waiting_sched_edit_time":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            
            try:
                parts = message.lower().strip().split()
                stype = parts[0]
                tz = gettz("America/Porto_Velho")
                schedule_time = None
                daily_time = None
                
                if stype == "once":
                    dt = datetime.strptime(f"{parts[1]} {parts[2]}", "%d/%m/%Y %H:%M").replace(tzinfo=tz)
                    schedule_time = dt.astimezone(timezone.utc)
                elif stype == "daily":
                    daily_time = datetime.strptime(parts[1], "%H:%M").time()
                else:
                    raise ValueError
                
                phone = state["phone"]
                sid = state["edit_id"]
                scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
                target = next((s for s in scheduled if s["id"] == sid), None)

                state["teleshare"].session_storage.update_scheduled_message_schedule(sid, stype, schedule_time, daily_time)
                
                # Navegação Fluida
                target_rid = target['redirection_ids'][0] if target and target.get('redirection_ids') else None
                btns = []
                if target_rid:
                    btns.append([Button.inline(f"📂 Voltar para {target_rid}", f"sched_group:{target_rid}".encode())])
                btns.append([Button.inline("🤖 Menu Principal", b"menu_main")])

                await event.respond(f"✅ Horário do agendamento {sid} atualizado!", buttons=btns)
                del user_states[user_id]
            except:
                await event.respond("❌ Formato inválido. Use `daily 15:00` ou `once DD/MM/AAAA HH:MM`.")
            return

        # --- PROCESSA O NOVO LINK RESERVA (EDIT) ---
        if state["state"] == "waiting_sched_new_backup_value":
            if message.lower() == '/cancel':
                # 1. Busca a mensagem mesmo no cancelamento para saber para qual pasta voltar
                sid = state["edit_id"]
                phone = state["phone"]
                scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
                target = next((s for s in scheduled if s["id"] == sid), None)
                target_rid = target['redirection_ids'][0] if target and target.get('redirection_ids') else None
                
                btns = []
                if target_rid:
                    btns.append([Button.inline(f"📂 Voltar para {target_rid}", f"sched_group:{target_rid}".encode())])
                btns.append([Button.inline("🤖 Menu Principal", b"menu_main")])
                
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=btns)
                return
            
            sid = state["edit_id"]
            phone = state["phone"]
            orig_link = state["original_link"]
            
            # Busca a mensagem para processar a alteração
            scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.respond("❌ Erro: Agendamento não encontrado.")
                del user_states[user_id]
                return

            msg_data = target["message_data"]
            backups = msg_data.get("backups", {})
            
            # Chave normalizada para o dicionário
            key = orig_link
            if not key.startswith('http'): key = 'https://' + key
            
            status_msg = ""
            if message.lower() == '/delete':
                if key in backups:
                    del backups[key]
                    status_msg = "🗑️ Reserva removida."
                else:
                    status_msg = "⚠️ Nenhuma reserva existia para este link."
            else:
                # VALIDAÇÃO DE ENTRADA
                new_val = message.strip()
                is_link = "t.me/" in new_val or "telegram.me/" in new_val
                is_mention = new_val.startswith("@")

                if not is_link and not is_mention:
                    await event.respond("❌ Inválido. Envie um link válido (t.me/...) ou um @usuario.")
                    return
                
                # PADRONIZAÇÃO AUTOMÁTICA
                if is_link and not new_val.startswith("http"):
                    new_val = "https://" + new_val
                
                backups[key] = new_val
                status_msg = f"✅ Reserva salva: `{new_val}`"

            # Salva a alteração no banco de dados
            msg_data["backups"] = backups
            state["teleshare"].session_storage.update_scheduled_message_data(sid, msg_data)
            
            # IMPLEMENTAÇÃO DA NAVEGAÇÃO FLUIDA
            target_rid = target['redirection_ids'][0] if target.get('redirection_ids') else None
            btns = []
            if target_rid:
                # Botão para voltar direto para a pasta (agiliza a edição de várias mensagens)
                btns.append([Button.inline(f"📂 Voltar para {target_rid}", f"sched_group:{target_rid}".encode())])
            btns.append([Button.inline("🤖 Menu Principal", b"menu_main")])

            await event.respond(status_msg, buttons=btns)
            del user_states[user_id]
            return

        if state["state"] == "waiting_sched_new_link":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            
            raw_new = message.strip()
            
            # 1. Validação (Aceita t.me, telegram.me OU @)
            is_link = "t.me/" in raw_new or "telegram.me/" in raw_new
            is_mention = raw_new.startswith("@")
            
            if not is_link and not is_mention:
                 await event.respond("⚠️ Inválido. Envie um link (t.me/...) ou um usuário (@usuario).")
                 return
            
            # 2. Prepara versões (Texto Visual vs URL Funcional)
            new_text_val = raw_new # O que vai aparecer escrito no texto
            
            # O que vai dentro de botões/hyperlinks (precisa ser URL completa)
            if is_mention:
                # Converte @usuario -> https://t.me/usuario para botões funcionarem
                new_url_val = f"https://t.me/{raw_new[1:]}"
            else:
                if not raw_new.startswith("http"):
                    new_url_val = "https://" + raw_new
                else:
                    new_url_val = raw_new

            phone = state["phone"]
            sid = state["edit_id"]
            old_link = state["old_link_value"]
            
            scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone, active_only=False)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.respond("Erro: Agendamento não encontrado.")
                del user_states[user_id]
                return
            
            msg_data = target["message_data"]
            
            # --- SUBSTITUIÇÃO INTELIGENTE V2 ---
            
            # A. No Texto Visível (Usa o formato que o usuário mandou, ex: @novo)
            if "text" in msg_data and msg_data["text"]:
                # Substitui URL completa antiga
                msg_data["text"] = msg_data["text"].replace(old_link, new_text_val)
                
                # Substitui versão curta antiga (t.me/...)
                simple_old = old_link.replace("https://", "").replace("http://", "")
                msg_data["text"] = msg_data["text"].replace(simple_old, new_text_val)
                
                # Substitui versão mention antiga (se o link antigo era um perfil)
                if old_link.startswith("https://t.me/"):
                    possible_mention = "@" + old_link.split("t.me/")[-1].strip("/")
                    msg_data["text"] = msg_data["text"].replace(possible_mention, new_text_val)
                elif old_link.startswith("@"):
                     msg_data["text"] = msg_data["text"].replace(old_link, new_text_val)

            # B. Nas Entidades (Hyperlinks) e Botões (Usa a versão URL: https://t.me/novo)
            if "entities" in msg_data:
                for ent in msg_data["entities"]:
                    if ent.get("type") == "MessageEntityTextUrl":
                        if ent.get("url") == old_link:
                            ent["url"] = new_url_val
            
            if "buttons" in msg_data:
                for btn in msg_data["buttons"]:
                    if btn.get("url") == old_link:
                        btn["url"] = new_url_val
            
            # C. Limpeza de Backups Antigos (já que o link principal mudou)
            backups = msg_data.get("backups", {})
            # Normaliza chaves para remover
            keys_to_remove = []
            check_olds = [old_link, old_link.replace("https://", "").replace("http://", "")]
            if old_link.startswith("https://t.me/"): check_olds.append("@" + old_link.split("t.me/")[-1])
            
            for key in backups.keys():
                # Remove se a chave do backup bater com o link antigo (normalizado)
                norm_key = key
                if not norm_key.startswith("http") and not norm_key.startswith("@"): norm_key = "https://" + norm_key
                
                for co in check_olds:
                    norm_old = co
                    if not norm_old.startswith("http") and not norm_old.startswith("@"): norm_old = "https://" + norm_old
                    if norm_key == norm_old:
                        keys_to_remove.append(key)
            
            for k in keys_to_remove: del backups[k]
            msg_data["backups"] = backups

            state["teleshare"].session_storage.update_scheduled_message_data(sid, msg_data)
            
            await event.respond(f"✅ Link atualizado com sucesso!\n`{old_link}` -> `{new_text_val}`", buttons=get_main_menu())
            del user_states[user_id]
            return

        # --- AGENDAMENTOS (CRIAÇÃO) ---
        if state["state"] == "waiting_schedule_redirections":
            if message.lower() == '/done':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            try:
                ids = [r.strip() for r in message.split(',')]
                valid_ids = storage.get_redirections(state["phone"]).keys()
                if any(x not in valid_ids for x in ids):
                    await event.respond(f"❌ Um dos sistemas não existe.", buttons=get_back_button(b"menu_sched"))
                    return
                state["redirection_ids"] = ids
                await event.respond("📅 **Tipo de Agendamento**\n1. `once 20/05/2025 14:00`\n2. `daily 15:00`", buttons=get_back_button(b"menu_sched"))
                user_states[user_id]["state"] = "waiting_schedule_type"
            except:
                await event.respond("Erro no formato.", buttons=get_back_button(b"menu_sched"))
            return

        if state["state"] == "waiting_schedule_type":
            try:
                parts = message.lower().strip().split()
                stype = parts[0]
                tz = gettz("America/Porto_Velho")
                if stype == "once":
                    dt = datetime.strptime(f"{parts[1]} {parts[2]}", "%d/%m/%Y %H:%M").replace(tzinfo=tz)
                    state.update({"schedule_type": "once", "schedule_time": dt.astimezone(timezone.utc), "daily_time": None})
                elif stype == "daily":
                    tm = datetime.strptime(parts[1], "%H:%M").time()
                    state.update({"schedule_type": "daily", "daily_time": tm, "schedule_time": None})
                else: raise ValueError
                await event.respond("📝 **Conteúdo do Agendamento**\nEnvie o texto, foto ou vídeo.\nFinalize com `/done`.", buttons=get_back_button(b"menu_sched"))
                user_states[user_id].update({"state": "waiting_schedule_message", "message_data": {"text": "", "media": [], "buttons": [], "entities": []}})
            except:
                await event.respond("❌ Formato inválido.", buttons=get_back_button(b"menu_sched"))
            return

        if state["state"] == "waiting_schedule_message":
            if message.lower() == '/done':
                if not state["message_data"]["text"] and not state["message_data"]["media"]:
                    await event.respond("❌ Vazio.", buttons=get_main_menu())
                    del user_states[user_id]
                    return

                # --- LÓGICA DE DETECÇÃO DE LINKS ---
                tg_links = get_telegram_links(state["message_data"])
                if tg_links:
                    state["detected_links_queue"] = tg_links
                    state["backups_configured"] = {}
                    
                    # Inicia o Wizard
                    first_link = tg_links[0]
                    state["state"] = "waiting_backup_link"
                    
                    await event.respond(
                        f"⚠️ **Detectei {len(tg_links)} link(s) do Telegram na mensagem!**\n\n"
                        "Deseja configurar links reserva para eles? (Bala na Agulha)\n"
                        "Se o link original cair, ele será substituído automaticamente pelo reserva.\n\n"
                        f"🔗 **Link 1:** `{first_link}`\n"
                        "Envie o **Link Reserva** para este, ou digite `/skip` para pular.",
                        buttons=get_back_button(b"menu_sched")
                    )
                    return
                
                # Se não houver links, salva direto
                sid = teleshare.session_storage.save_scheduled_message(state["phone"], state["redirection_ids"], state["message_data"], state["schedule_type"], state["schedule_time"], state["daily_time"])
                await event.respond(f"✅ **Agendado!** ID: `{sid}`", buttons=get_main_menu())
                del user_states[user_id]
                return

            if event.message.text:
                state["message_data"]["text"] = event.message.raw_text
                if event.message.entities:
                    serialized_entities = []
                    for ent in event.message.entities:
                        ent_dict = {"type": type(ent).__name__, "offset": ent.offset, "length": ent.length}
                        if hasattr(ent, "document_id"): ent_dict["document_id"] = ent.document_id
                        if hasattr(ent, "url"): ent_dict["url"] = ent.url
                        if hasattr(ent, "language"): ent_dict["language"] = ent.language
                        serialized_entities.append(ent_dict)
                    state["message_data"]["entities"] = serialized_entities
                await event.respond("✅ Texto salvo.")

            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                m = await event.respond("⏳ Processando mídia...")
                try:
                    path = await event.message.download_media()
                    attrs = []
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        v_attr = extract_video_metadata(path)
                        if v_attr: attrs.append(v_attr)
                        else: 
                            if getattr(event.message, 'document', None): attrs.extend(event.message.document.attributes)
                    else:
                        if getattr(event.message, 'document', None): attrs.extend(event.message.document.attributes)

                    saved = await userbot.send_file('me', path, caption="Media Cache", attributes=attrs, supports_streaming=True)
                    media_ref = {"type": "cloud_ref", "saved_source_chat": saved.chat_id, "saved_source_id": saved.id}
                    if isinstance(saved.media, types.MessageMediaPhoto):
                        media_ref.update({"media_type": "photo", "id": saved.media.photo.id, "access_hash": saved.media.photo.access_hash, "file_reference": base64.b64encode(saved.media.photo.file_reference).decode()})
                    elif isinstance(saved.media, types.MessageMediaDocument):
                        attr_list = []
                        for a in saved.media.document.attributes:
                            if isinstance(a, types.DocumentAttributeVideo):
                                attr_list.append({"type": "video", "duration": a.duration, "w": a.w, "h": a.h, "supports_streaming": a.supports_streaming})
                            elif isinstance(a, types.DocumentAttributeAudio):
                                attr_list.append({"type": "audio", "duration": a.duration, "title": a.title, "performer": a.performer})
                        media_ref.update({"media_type": "document", "id": saved.media.document.id, "access_hash": saved.media.document.access_hash, "file_reference": base64.b64encode(saved.media.document.file_reference).decode(), "attributes": attr_list})

                    state["message_data"]["media"].append(media_ref)
                    count = len(state["message_data"]["media"])
                    await m.edit(f"✅ **Mídia {count} adicionada!** Envie mais ou `/done`.")
                    if os.path.exists(path): os.remove(path)
                except Exception as e:
                    await m.edit(f"Erro: {e}")
            return

        # --- ESTADO NOVO: WIZARD DE LINKS RESERVA ---
        if state["state"] == "waiting_backup_link":
            current_link = state["detected_links_queue"][0]
            if message.lower() != "/skip":
                backup_link = message.strip()
                
                # VALIDAÇÃO ATUALIZADA: Aceita t.me, telegram.me OU @usuario
                is_link = "t.me/" in backup_link or "telegram.me/" in backup_link
                is_mention = backup_link.startswith("@")
                
                if not is_link and not is_mention:
                     await event.respond("⚠️ Formato inválido. Envie um link (t.me/...) ou um usuário (@usuario). Tente novamente ou use `/skip`.")
                     return

                # PADRONIZAÇÃO: Se for link curto (t.me/...), adiciona https://
                if is_link and not backup_link.startswith("http"):
                    backup_link = "https://" + backup_link
                
                normalized_key = current_link
                if not normalized_key.startswith('http') and not normalized_key.startswith('@'):
                    normalized_key = 'https://' + normalized_key
                    
                state["backups_configured"][normalized_key] = backup_link
                await event.respond(f"✅ Backup definido: `{backup_link}`")

            state["detected_links_queue"].pop(0)
            if state["detected_links_queue"]:
                next_link = state["detected_links_queue"][0]
                await event.respond(
                    f"🔗 **Próximo Link:** `{next_link}`\n"
                    "Envie o reserva ou `/skip`.",
                    buttons=get_back_button(b"menu_sched")
                )
                return
            else:
                state["message_data"]["backups"] = state["backups_configured"]
                sid = teleshare.session_storage.save_scheduled_message(
                    state["phone"], 
                    state["redirection_ids"], 
                    state["message_data"], 
                    state["schedule_type"], 
                    state["schedule_time"], 
                    state["daily_time"]
                )
                count_bkp = len(state["backups_configured"])
                await event.respond(f"✅ **Agendado com Sucesso!**\nID: `{sid}`\n🛡️ Backups configurados: {count_bkp}", buttons=get_main_menu())
                del user_states[user_id]
                return
        
        if state["state"] == "waiting_bulk_del_sched":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            try:
                ids_str = message.replace(' ', '').split(',')
                ids = [int(x) for x in ids_str if x.isdigit()]
                if not ids:
                    await event.respond("❌ Nenhum ID válido.", buttons=get_back_button(b"menu_sched"))
                    return
                teleshare.session_storage.delete_scheduled_messages_bulk(ids)
                await event.respond(f"✅ **{len(ids)} apagados!**", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Erro: {e}", buttons=get_back_button(b"menu_sched"))
            return

        # --- NOVO: INPUT DO WIZARD DE IMPORTAÇÃO ---
        if state["state"] == "waiting_import_link_replacement":
            new_link = message.strip()
            old_link = state["current_link_edit"]
            
            # Salva a substituição
            state["replacements"][old_link] = new_link
            
            # Remove o link atual da fila pois já foi processado
            if state["link_groups_queue"]:
                state["link_groups_queue"].pop(0)
            
            await event.respond(f"✅ Substituição salva: `{old_link}` -> `{new_link}`")
            
            # VERIFICA SE AINDA TEM MAIS LINKS
            if state["link_groups_queue"]:
                # Se tem mais, mostra botão para ir para o próximo
                await event.respond("Clique para continuar:", buttons=[[Button.inline("▶️ Próximo Link", b"sched_imp_wiz_start")]])
            else:
                # Se acabou, mostra botão para ver o Resumo Final
                await event.respond("✅ Todos os links verificados!", buttons=[[Button.inline("📝 Ver Resumo e Concluir", b"sched_imp_summ")]])
            return

    @client.on(events.NewMessage(pattern='/start'))
    async def start_command(event):
        user_states.pop(event.sender_id, None)
        await event.respond("🤖 **Bem-vindo ao TeleShare**\nEscolha uma opção:", buttons=get_main_menu())

    @client.on(events.NewMessage(pattern='/help'))
    async def help_command(event):
        await event.respond("**🤖 Ajuda**\nUse os botões para navegar.", buttons=get_back_button(b"menu_main"))

    @client.on(events.NewMessage(pattern='/connect'))
    async def connect_command_text(event):
        user_states[event.sender_id] = {"state": "waiting_phone", "teleshare": teleshare}
        await event.respond("📱 **Conectar**\nEnvie o número:", buttons=get_back_button(b"menu_main"))

    @client.on(events.NewMessage(pattern='/schedule'))
    async def schedule_command_text(event):
        await event.respond("📅 **Agendamentos**", buttons=[[Button.inline("📋 Listar", b"sched_list"), Button.inline("➕ Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_main")]])

    @client.on(events.NewMessage(pattern='/chats'))
    async def chats_command(event):
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == event.sender_id: phone = p; break
            except: continue
        if not phone:
            await event.respond("❌ Conecte uma conta.", buttons=get_main_menu())
            return
        msg = await event.respond("⏳ Buscando chats...")
        try:
            client = teleshare.clients[phone]
            dialogs = await client.get_dialogs()
            report = "**💬 Seus Chats:**\n"
            for d in dialogs: report += f"`{d.id}` - {d.name}\n"
            if len(report) > 4000:
                for i in range(0, len(report), 4000): await event.respond(report[i:i+4000])
            else: await msg.edit(report, buttons=get_main_menu())
        except Exception as e: await msg.edit(f"Erro: {e}")

    @client.on(events.NewMessage(pattern='/config'))
    async def config_command(event):
        await event.respond("⚙️ **Configurações de Visualização**\n\nPersonalize como as listas são exibidas para você.", 
                          buttons=[[Button.inline("📅 Ordenar Agendamentos", b"conf_sched_menu")],
                                   [Button.inline("🔄 Ordenar Repasses", b"conf_redir_menu")],
                                   [Button.inline("🔙 Voltar ao Menu", b"menu_main")]])

    @client.on(events.NewMessage(pattern='/backup'))
    async def backup_command(event):
        if await teleshare.backup_all_data(): await event.respond("✅ Backup salvo.")
        else: await event.respond("❌ Falha no backup.")

    @client.on(events.NewMessage(pattern='/schedule_list'))
    async def schedule_list_text(event):
        phone = None
        for p, c in teleshare.clients.items():
            if c.session.auth_key.key == client.session.auth_key.key: phone = p; break
        if not phone: return
        scheduled = teleshare.session_storage.get_scheduled_messages(phone)
        if not scheduled:
            await event.respond("📭 Vazio.", buttons=get_back_button(b"menu_main"))
            return
        btns = [[Button.inline(f"🆔 {m['id']}", f"manage_sched:{m['id']}".encode())] for m in scheduled]
        await event.respond("📅 **Agendamentos:**", buttons=btns)