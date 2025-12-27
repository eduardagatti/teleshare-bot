# handlers/commands.py
import logging
import os
import base64
import subprocess
import json
from telethon.tl.types import DocumentAttributeVideo
from telethon import events, Button
from telethon.tl import functions, types
from utils.filters import validate_phone_number
from handlers.messages import setup_message_handlers
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError
from datetime import datetime, time, timezone
from dateutil.tz import gettz
from dateutil.parser import parse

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

async def setup_command_handlers(client, storage, teleshare):

    # -------------------------------------------------------------------------
    # 1. GERENCIADOR DE CALLBACKS (CLIQUES NOS BOTÕES)
    # -------------------------------------------------------------------------
    @client.on(events.CallbackQuery)
    async def callback_handler(event):
        try:
            data = event.data.decode('utf-8')
        except:
            return # Ignora dados inválidos
            
        user_id = event.sender_id
        
        # Busca o telefone da sessão ativa do usuário
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == user_id:
                    phone = p
                    break
            except: continue

        # --- MENU PRINCIPAL E NAVEGAÇÃO ---
        if data == "menu_main":
            user_states.pop(user_id, None)
            await event.edit("🤖 **Painel de Controle TeleShare**\n\nEscolha uma opção para começar:", buttons=get_main_menu())

        # --- CONEXÃO DE CONTA ---
        elif data == "menu_connect":
            user_states[user_id] = {"state": "waiting_phone", "teleshare": teleshare}
            await event.edit(
                "📱 **Conectar Nova Conta**\n\n"
                "Por favor, envie o número de telefone no formato internacional.\n"
                "Exemplo: `5511987654321`",
                buttons=get_back_button(b"menu_main")
            )

        # --- GERENCIAMENTO DE REPASSES ---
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
            
            # Cria um botão para cada repasse
            btns = []
            for rid, config in redirections.items():
                status_icon = "🟢" if config.get("active", True) else "🔴"
                btns.append([Button.inline(f"{status_icon} {rid}", f"manage_redir:{rid}".encode())])
            btns.append([Button.inline("🔙 Voltar", b"menu_redir")])
            
            await event.edit("📋 **Seus Sistemas de Repasse:**\nClique em um para gerenciar:", buttons=btns)

        elif data == "redir_add":
            if not phone:
                await event.answer("❌ Conecte uma conta primeiro!", alert=True)
                return
            user_states[user_id] = {"state": "waiting_redir_name", "phone": phone}
            await event.edit("🆕 **Novo Repasse**\n\nDigite o **NOME** para identificar este sistema (Ex: `VIP_Futebol`, `Canal_Noticias`):", 
                           buttons=get_back_button(b"menu_redir"))

        # --- GESTÃO DE UM REPASSE ESPECÍFICO ---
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
            await callback_handler(events.CallbackQuery(event.original_update, data=f"manage_redir:{rid}".encode()))

        elif data.startswith("del_redir_conf:"):
            rid = data.split(":")[1]
            
            # Aviso de agendamentos vinculados
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            count_linked = sum(1 for m in scheduled if rid in m['redirection_ids'])
            
            warning_extra = ""
            if count_linked > 0:
                warning_extra = f"\n\n⚠️ **ATENÇÃO:** Existem **{count_linked}** mensagens agendadas para este sistema. Ao continuar, elas serão **AUTOMATICAMENTE EXCLUÍDAS**!"

            await event.edit(f"⚠️ **Tem certeza que deseja apagar o repasse `{rid}`?**\nIsso não pode ser desfeito.{warning_extra}", 
                           buttons=[[Button.inline("🗑️ Sim, Apagar Tudo", f"del_redir_do:{rid}".encode())], [Button.inline("🔙 Cancelar", f"manage_redir:{rid}".encode())]])

        elif data.startswith("del_redir_do:"):
            rid = data.split(":")[1]
            
            # 1. Remove agendamentos e o sistema
            teleshare.session_storage.delete_scheduled_messages_by_redirection_id(phone, rid)
            storage.remove_redirection(phone, rid)
            
            # 2. Envia um alerta rápido
            await event.answer("✅ Sistema removido com sucesso!", alert=False)
            
            # 3. Atualiza a tela para a lista de repasses (Refresh)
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
            await callback_handler(events.CallbackQuery(event.original_update, data=f"conf_filters:{rid}".encode()))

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

        elif data == "sched_list":
            if not phone: return
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            
            if not scheduled:
                await event.edit("📭 **Nenhum agendamento ativo.**", buttons=[[Button.inline("➕ Criar Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_sched")]])
                return
            
            # Agrupar por Sistema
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

        # --- VISUALIZAR PASTA (Com opção de apagar todas) ---
        elif data.startswith("sched_group:"):
            target_rid = data.split(":")[1]
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            msgs_in_group = [m for m in scheduled if target_rid in m['redirection_ids']]
            
            if not msgs_in_group:
                await event.answer("Nenhum agendamento neste grupo.", alert=True)
                await callback_handler(events.CallbackQuery(event.original_update, data=b"sched_list"))
                return

            btns = []
            
            # 1. Lista as mensagens
            for msg in msgs_in_group:
                label = f"🆔 {msg['id']} | {msg['schedule_type'].upper()}"
                btns.append([Button.inline(label, f"manage_sched:{msg['id']}".encode())])
            
            # 2. Botão de Apagar Tudo (Agora no final)
            btns.append([Button.inline("🗑️ Apagar Todas Deste Sistema", f"del_group_conf:{target_rid}".encode())])
            
            # 3. Botão Voltar
            btns.append([Button.inline("🔙 Voltar p/ Sistemas", b"sched_list")])
            
            await event.edit(f"📂 **Agendamentos de: `{target_rid}`**", buttons=btns)

        # --- NOVO: CONFIRMAÇÃO DE EXCLUSÃO DE GRUPO ---
        elif data.startswith("del_group_conf:"):
            target_rid = data.split(":")[1]
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            count = sum(1 for m in scheduled if target_rid in m['redirection_ids'])
            
            await event.edit(
                f"⚠️ **ATENÇÃO!**\n\n"
                f"Você está prestes a apagar **{count}** mensagens agendadas para o sistema `{target_rid}`.\n\n"
                "Tem certeza que deseja continuar?",
                buttons=[
                    [Button.inline("🗑️ Sim, Apagar Tudo", f"del_group_do:{target_rid}".encode())],
                    [Button.inline("🔙 Cancelar", f"sched_group:{target_rid}".encode())]
                ]
            )

        # --- NOVO: EXECUÇÃO DE EXCLUSÃO DE GRUPO ---
        elif data.startswith("del_group_do:"):
            target_rid = data.split(":")[1]
            
            # 1. Executa a exclusão
            teleshare.session_storage.delete_scheduled_messages_by_redirection_id(phone, target_rid)
            
            # 2. Feedback visual (Toast)
            await event.answer("✅ Mensagens do sistema removidas!", alert=False)
            
            # 3. RECONSTRUÇÃO DA LISTA DE SISTEMAS (REFRESH MANUAL)
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            
            if not scheduled:
                await event.edit("📭 **Nenhum agendamento ativo.**", buttons=[[Button.inline("➕ Criar Novo", b"sched_add")], [Button.inline("🔙 Voltar", b"menu_sched")]])
            else:
                # Reagrupa as mensagens restantes por sistema
                groups = {}
                for msg in scheduled:
                    for rid in msg['redirection_ids']:
                        if rid not in groups: groups[rid] = []
                        groups[rid].append(msg)
                
                btns = []
                for rid, msgs in groups.items():
                    btns.append([Button.inline(f"📂 {rid} ({len(msgs)})", f"sched_group:{rid}".encode())])
                
                btns.append([Button.inline("🔙 Voltar", b"menu_sched")])
                
                # Edita a mensagem removendo a confirmação e voltando para a lista de pastas
                await event.edit("📅 **Selecione um Sistema para ver os agendamentos:**", buttons=btns)
                
        elif data.startswith("manage_sched:"):
            sid = int(data.split(":")[1])
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            target = next((s for s in scheduled if s["id"] == sid), None)
            if not target:
                await event.answer("Agendamento não existe mais.", alert=True)
                await callback_handler(events.CallbackQuery(event.original_update, data=b"sched_list"))
                return

            preview = target['message_data'].get('text', 'Mídia')[:50]
            txt = (f"📅 **Agendamento ID {sid}**\n\n"
                   f"**Tipo:** {target['schedule_type']}\n"
                   f"**Sistemas:** {', '.join(target['redirection_ids'])}\n"
                   f"**Conteúdo:** `{preview}...`")

            # MENU PRINCIPAL DE EDIÇÃO
            btns = [
                [Button.inline("📝 Editar (Menu)", f"sched_edit_menu:{sid}".encode())],
                [Button.inline("🗑️ Remover", f"sched_del_conf:{sid}".encode())],
                [Button.inline("🔙 Voltar", b"sched_list")]
            ]
            await event.edit(txt, buttons=btns)

        # --- NOVO: MENU DE ESCOLHA DE EDIÇÃO ---
        elif data.startswith("sched_edit_menu:"):
            sid = int(data.split(":")[1])
            await event.edit(
                f"📝 **O que deseja editar no agendamento {sid}?**\n\n"
                "Escolha uma opção:",
                buttons=[
                    [Button.inline("✏️ Apenas Texto", f"sched_edit_text:{sid}".encode())],
                    [Button.inline("🖼️ Apenas Mídia", f"sched_edit_media:{sid}".encode())],
                    [Button.inline("🔄 Substituir Tudo", f"sched_edit_all:{sid}".encode())],
                    [Button.inline("⏰ Alterar Horário", f"sched_edit_time:{sid}".encode())],
                    [Button.inline("🔙 Voltar", f"manage_sched:{sid}".encode())]
                ]
            )

        # --- NOVOS CALLBACKS DE EDIÇÃO ---
        elif data.startswith("sched_edit_text:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_text", "phone": phone, "teleshare": teleshare, "edit_id": sid}
            await event.edit(f"✏️ **Editando Texto (ID {sid})**\n\nEnvie o novo texto.\nO texto anterior será substituído, mas as mídias (se houver) serão mantidas.\n\nUse `/cancel` para cancelar.", buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))

        elif data.startswith("sched_edit_media:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_media_only", "phone": phone, "teleshare": teleshare, "edit_id": sid, "new_media": []}
            await event.edit(f"🖼️ **Editando Mídia (ID {sid})**\n\nEnvie as novas fotos/vídeos.\nO texto/legenda atual será mantido.\n\nEnvie `/done` quando terminar de enviar as mídias.", buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))

        elif data.startswith("sched_edit_time:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {"state": "waiting_sched_edit_time", "phone": phone, "teleshare": teleshare, "edit_id": sid}
            await event.edit(
                f"⏰ **Alterando Horário (ID {sid})**\n\n"
                "Envie o novo horário no formato:\n"
                "- `daily 16:00`\n"
                "- `once 25/12/2025 10:00`\n\n"
                "Use `/cancel` para cancelar.", 
                buttons=get_back_button(f"sched_edit_menu:{sid}".encode())
            )

        elif data.startswith("sched_edit_all:"):
            sid = int(data.split(":")[1])
            user_states[user_id] = {
                "state": "waiting_schedule_edit_media", # Reutiliza a logica antiga de substituir tudo
                "phone": phone,
                "teleshare": teleshare,
                "edit_id": sid,
                "message_data": {"text": "", "media": [], "buttons": [], "entities": []}
            }
            await event.edit(f"🔄 **Substituindo Agendamento {sid}**\n\nEnvie a NOVA mensagem completa (Texto + Mídia).\nEnvie `/done` para salvar.", 
                           buttons=get_back_button(f"sched_edit_menu:{sid}".encode()))
        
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
                    elif result:
                        await event.respond(
                            f"📩 Um código foi enviado para {phone}.\n"
                            "Envie aqui com o prefixo 'aa' (Ex: `aa12345`).\n"
                            "O prefixo evita bloqueios do Telegram.",
                            buttons=get_back_button(b"menu_connect")
                        )
                        user_states[user_id] = {
                            "state": "waiting_auth",
                            "teleshare": state["teleshare"],
                            "client": result,
                            "phone": phone,
                            "attempts": 0
                        }
                    else:
                        await event.respond(f"❌ Erro ao conectar {phone}. Tente novamente.", buttons=get_back_button(b"menu_connect"))
                except Exception as e:
                    await event.respond(f"❌ Erro crítico: {e}", buttons=get_back_button(b"menu_main"))
            else:
                await event.respond("❌ Número inválido. Tente novamente.", buttons=get_back_button(b"menu_connect"))
            return

        if state["state"] == "waiting_auth":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond("❌ Máximo de tentativas. Reinicie o processo.", buttons=get_main_menu())
                    await state["client"].disconnect()
                    del user_states[user_id]
                    return
                
                code = message.strip()
                if code.lower().startswith("aa"): code = code[2:]
                
                await state["client"].sign_in(state["phone"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Sucesso! {state['phone']} conectado.", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if isinstance(e, SessionPasswordNeededError):
                    await event.respond("🔐 Esta conta tem Verificação em Duas Etapas (2FA).\nEnvie a senha com o prefixo 'aa' (Ex: `aa1234`):")
                    user_states[user_id]["state"] = "waiting_2fa"
                    return
                await event.respond(f"❌ Erro na autenticação: {str(e)}", buttons=get_back_button(b"menu_connect"))
            return

        if state["state"] == "waiting_2fa":
            try:
                password = message.strip()
                if password.lower().startswith("aa"): password = password[2:]
                
                await state["client"].sign_in(password=password)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Conectado com 2FA com sucesso!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Senha incorreta ou erro: {str(e)}", buttons=get_back_button(b"menu_connect"))
            return

        # --- CRIAÇÃO DE REPASSES ---
        if state["state"] == "waiting_redir_name":
            user_states[user_id].update({"state": "waiting_sources_destinations", "redirection_id": message, "is_edit": False})
            await event.respond(
                f"🆕 Criando Repasse: `{message}`\n\n"
                "Agora envie as IDs de Fonte e Destino **(sem o sinal de menos)**:\n"
                "`FONTE1,FONTE2 - DESTINO1,DESTINO2`\n\n"
                "Exemplo: `10012345 - 10098765`",
                buttons=get_back_button(b"menu_redir")
            )
            return

        if state["state"] == "waiting_sources_destinations":
            if message.startswith('/'): return
            try:
                parts = message.split('-')
                if len(parts) != 2: raise ValueError("Formato inválido. Use FONTE - DESTINO")
                
                sources = [s.strip() for s in parts[0].split(',')]
                destinations = [d.strip() for d in parts[1].split(',')]
                
                # --- LÓGICA ROBUSTA DE CORREÇÃO DE IDs ---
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
                    await event.respond(f"✅ Repasse `{rid}` criado com sucesso!", buttons=get_main_menu())
                
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Erro: {e}\nTente novamente.", buttons=get_back_button(b"menu_redir"))
            return

        # --- LISTAS (Whitelist, Blacklist, Watermark, Transforms) ---
        if state["state"] == "configuring_filters":
            # (Lógica mantida)
            pass 

        if state["state"] == "configuring_whitelist":
            if message.lower() == '/done':
                storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"])
                await event.respond("✅ Whitelist salva.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["whitelist"] = []
                await event.respond("🗑️ Whitelist limpa. Adicione palavras ou envie `/done`.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["whitelist"].extend(words)
            await event.respond(f"➕ {len(words)} palavras adicionadas. Total: {len(state['whitelist'])}.\nEnvie mais ou `/done` para salvar.")
            return

        if state["state"] == "configuring_blacklist":
            if message.lower() == '/done':
                storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"])
                await event.respond("✅ Blacklist salva.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["blacklist"] = []
                await event.respond("🗑️ Blacklist limpa.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["blacklist"].extend(words)
            await event.respond(f"➕ {len(words)} palavras adicionadas. Total: {len(state['blacklist'])}.\nEnvie mais ou `/done` para salvar.")
            return

        if state["state"] == "configuring_watermark":
            rid = state["redirection_id"]
            if message.lower() == '/done':
                del user_states[user_id]
                await event.respond("Operação concluída.", buttons=get_main_menu())
                return
            if message.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], rid)
                t = redirection.get("transformations", {}).copy()
                if "watermark" in t: del t["watermark"]
                storage.update_redirection_transformations(state["phone"], rid, t)
                await event.respond(f"✅ Marca d'água removida de `{rid}`.", buttons=get_main_menu())
                del user_states[user_id]
                return
            
            redirection = storage.get_redirection(state["phone"], rid)
            t = redirection.get("transformations", {}).copy()
            t["watermark"] = message
            storage.update_redirection_transformations(state["phone"], rid, t)
            await event.respond(f"✅ Marca d'água definida: `{message}`", buttons=get_main_menu())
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
                await event.respond("🗑️ Transformações limpas.", buttons=get_main_menu())
                del user_states[user_id]
                return

            try:
                if "→" in message or "->" in message:
                    message = message.replace("->", "→")
                    parts = message.split("→")
                    state["transformations"].setdefault("replacements", []).append((parts[0].strip(), parts[1].strip()))
                    await event.respond(f"➕ Substituição: `{parts[0].strip()}` -> `{parts[1].strip()}`")
                elif message.lower().startswith("formato"):
                    fmt = message[7:].strip()
                    if "[[Message.Text]]" not in fmt:
                        await event.respond("❌ O formato deve conter `[[Message.Text]]`.")
                        return
                    state["transformations"]["format"] = fmt
                    await event.respond(f"➕ Formato definido.")
                else:
                    await event.respond("❌ Formato inválido. Use `velho -> novo` ou `formato ...`")
            except Exception as e:
                await event.respond(f"Erro: {e}")
            return
        
        # --- NOVOS ESTADOS DE EDIÇÃO INDIVIDUAL ---
        
        # 1. EDITAR APENAS O TEXTO
        if state["state"] == "waiting_sched_edit_text":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            
            # Recupera dados atuais
            phone = state["phone"]
            sid = state["edit_id"]
            scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone)
            target = next((s for s in scheduled if s["id"] == sid), None)
            
            if not target:
                await event.respond("Erro: Agendamento não encontrado.")
                del user_states[user_id]
                return

            # Copia dados antigos e atualiza só o texto
            new_data = target["message_data"].copy()
            new_data["text"] = event.message.raw_text
            
            # Processa entidades (emojis premium/negrito)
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
            await event.respond(f"✅ Texto do agendamento {sid} atualizado!", buttons=get_main_menu())
            del user_states[user_id]
            return

        # 2. EDITAR APENAS A MÍDIA
        if state["state"] == "waiting_sched_edit_media_only":
            sid = state["edit_id"]
            
            if message.lower() == '/done':
                if not state["new_media"]:
                    await event.respond("Nenhuma mídia nova enviada. Operação cancelada.", buttons=get_main_menu())
                    del user_states[user_id]
                    return
                
                phone = state["phone"]
                scheduled = state["teleshare"].session_storage.get_scheduled_messages(phone)
                target = next((s for s in scheduled if s["id"] == sid), None)
                
                if target:
                    # Mantém o texto antigo, substitui a lista de mídia
                    new_data = target["message_data"].copy()
                    new_data["media"] = state["new_media"] 
                    state["teleshare"].session_storage.update_scheduled_message_data(sid, new_data)
                    await event.respond(f"✅ Mídia do agendamento {sid} atualizada!", buttons=get_main_menu())
                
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
                    # ... (Mesma lógica de serialização de mídia que já existe no seu código) ...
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

        # 3. EDITAR HORÁRIO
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
                
                state["teleshare"].session_storage.update_scheduled_message_schedule(state["edit_id"], stype, schedule_time, daily_time)
                await event.respond(f"✅ Horário do agendamento {state['edit_id']} atualizado!", buttons=get_main_menu())
                del user_states[user_id]
            except:
                await event.respond("❌ Formato inválido. Use `daily 15:00` ou `once DD/MM/AAAA HH:MM`.")
            return

        # --- AGENDAMENTOS ---
        if state["state"] == "waiting_schedule_redirections":
            if message.lower() == '/done':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            try:
                ids = [r.strip() for r in message.split(',')]
                valid_ids = storage.get_redirections(state["phone"]).keys()
                if any(x not in valid_ids for x in ids):
                    await event.respond(f"❌ Um dos sistemas não existe. Tente novamente ou use `/done`.", buttons=get_back_button(b"menu_sched"))
                    return
                
                state["redirection_ids"] = ids
                await event.respond(
                    "📅 **Tipo de Agendamento**\n\n"
                    "1. `once 20/05/2025 14:00` (Uma vez)\n"
                    "2. `daily 15:00` (Todo dia)\n\n"
                    "Envie o comando abaixo:",
                    buttons=get_back_button(b"menu_sched")
                )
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
                else:
                    raise ValueError
                
                await event.respond("📝 **Conteúdo do Agendamento**\n\nEnvie o texto, foto ou vídeo.\nQuando terminar, envie `/done`.", buttons=get_back_button(b"menu_sched"))
                user_states[user_id].update({"state": "waiting_schedule_message", "message_data": {"text": "", "media": [], "buttons": [], "entities": []}})
            except:
                await event.respond("❌ Formato inválido. Use `daily 15:00` ou `once DD/MM/AAAA HH:MM`.")
            return

        if state["state"] == "waiting_schedule_message":
            if message.lower() == '/done':
                if not state["message_data"]["text"] and not state["message_data"]["media"]:
                    await event.respond("❌ Agendamento vazio cancelado.", buttons=get_main_menu())
                else:
                    sid = teleshare.session_storage.save_scheduled_message(
                        state["phone"], state["redirection_ids"], state["message_data"],
                        state["schedule_type"], state["schedule_time"], state["daily_time"]
                    )
                    await event.respond(f"✅ **Agendado com sucesso!** ID: `{sid}`", buttons=get_main_menu())
                del user_states[user_id]
                return

            # --- CAPTURA DE TEXTO E ENTIDADES (EMOJIS PREMIUM) ---
            if event.message.text:
                state["message_data"]["text"] = event.message.raw_text
                
                if event.message.entities:
                    serialized_entities = []
                    for ent in event.message.entities:
                        ent_dict = {
                            "type": type(ent).__name__,
                            "offset": ent.offset,
                            "length": ent.length
                        }
                        if hasattr(ent, "document_id"): 
                            ent_dict["document_id"] = ent.document_id
                        if hasattr(ent, "url"):
                            ent_dict["url"] = ent.url
                        if hasattr(ent, "language"):
                            ent_dict["language"] = ent.language
                            
                        serialized_entities.append(ent_dict)
                    
                    state["message_data"]["entities"] = serialized_entities
                
                await event.respond("✅ Texto salvo. Envie mídias se houver ou `/done`.")

            # --- CAPTURA DE MÍDIA ---
            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                if not userbot: 
                    await event.respond("❌ Userbot offline.")
                    return
                
                m = await event.respond("⏳ Processando mídia...")
                try:
                    path = await event.message.download_media()
                    attrs = []
                    
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        v_attr = extract_video_metadata(path)
                        if v_attr: attrs.append(v_attr)
                        else: 
                            if getattr(event.message, 'document', None): 
                                attrs.extend(event.message.document.attributes)
                    else:
                        if getattr(event.message, 'document', None):
                             attrs.extend(event.message.document.attributes)

                    saved = await userbot.send_file('me', path, caption="Media Cache", attributes=attrs, supports_streaming=True)
                    
                    media_ref = {
                        "type": "cloud_ref",
                        "saved_source_chat": saved.chat_id,
                        "saved_source_id": saved.id
                    }
                    if isinstance(saved.media, types.MessageMediaPhoto):
                        media_ref.update({
                            "media_type": "photo",
                            "id": saved.media.photo.id,
                            "access_hash": saved.media.photo.access_hash,
                            "file_reference": base64.b64encode(saved.media.photo.file_reference).decode()
                        })
                    elif isinstance(saved.media, types.MessageMediaDocument):
                        attr_list = []
                        for a in saved.media.document.attributes:
                            if isinstance(a, types.DocumentAttributeVideo):
                                attr_list.append({"type": "video", "duration": a.duration, "w": a.w, "h": a.h, "supports_streaming": a.supports_streaming})
                            elif isinstance(a, types.DocumentAttributeAudio):
                                attr_list.append({"type": "audio", "duration": a.duration, "title": a.title, "performer": a.performer})
                        
                        media_ref.update({
                            "media_type": "document",
                            "id": saved.media.document.id,
                            "access_hash": saved.media.document.access_hash,
                            "file_reference": base64.b64encode(saved.media.document.file_reference).decode(),
                            "attributes": attr_list
                        })

                    state["message_data"]["media"].append(media_ref)
                    
                    # --- MELHORIA: MENSAGEM MAIS INFORMATIVA COM CONTAGEM ---
                    count = len(state["message_data"]["media"])
                    await m.edit(f"✅ **Mídia {count} adicionada à fila!**\n\n📸 Envie mais fotos/vídeos para criar um álbum ou envie `/done` para finalizar.")
                    
                    if os.path.exists(path): os.remove(path)
                except Exception as e:
                    logger.error(f"Media Error: {e}")
                    await m.edit(f"❌ Erro ao salvar mídia: {e}")
            return
        
        # --- EDIÇÃO DE AGENDAMENTO (Lógica de Entidades Corrigida) ---
        if state["state"] == "waiting_schedule_edit_media":
            if message.lower() == '/done':
                teleshare.session_storage.update_scheduled_message_data(state["edit_id"], state["message_data"])
                await event.respond("✅ Agendamento atualizado!", buttons=get_main_menu())
                del user_states[user_id]
                return
            
            if event.message.text:
                state["message_data"]["text"] = event.message.raw_text
                
                # Mesma correção de Entidades/Premium Emojis aqui
                if event.message.entities:
                    serialized_entities = []
                    for ent in event.message.entities:
                        ent_dict = {
                            "type": type(ent).__name__,
                            "offset": ent.offset,
                            "length": ent.length
                        }
                        if hasattr(ent, "document_id"): 
                            ent_dict["document_id"] = ent.document_id
                        if hasattr(ent, "url"):
                            ent_dict["url"] = ent.url
                        if hasattr(ent, "language"):
                            ent_dict["language"] = ent.language
                            
                        serialized_entities.append(ent_dict)
                    
                    state["message_data"]["entities"] = serialized_entities
                
                await event.respond("✅ Novo texto salvo (com emojis premium). Envie mídias ou `/done`.")

            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                m = await event.respond("⏳ Atualizando mídia...")
                try:
                    path = await event.message.download_media()
                    attrs = [] 
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        v_attr = extract_video_metadata(path)
                        if v_attr: attrs.append(v_attr)
                        else: 
                            if getattr(event.message, 'document', None): 
                                attrs.extend(event.message.document.attributes)
                    else:
                        if getattr(event.message, 'document', None):
                             attrs.extend(event.message.document.attributes)
                    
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

                        media_ref.update({
                            "media_type": "document", 
                            "id": saved.media.document.id, 
                            "access_hash": saved.media.document.access_hash, 
                            "file_reference": base64.b64encode(saved.media.document.file_reference).decode(),
                            "attributes": attr_list
                        })
                    
                    state["message_data"]["media"] = [media_ref]
                    await m.edit("✅ Mídia atualizada.")
                    if os.path.exists(path): os.remove(path)
                except Exception as e:
                    await m.edit(f"Erro: {e}")
            return
        
        # --- EXCLUSÃO EM MASSA ---
        if state["state"] == "waiting_bulk_del_sched":
            if message.lower() == '/cancel':
                del user_states[user_id]
                await event.respond("Cancelado.", buttons=get_main_menu())
                return
            
            try:
                ids_str = message.replace(' ', '').split(',')
                ids = [int(x) for x in ids_str if x.isdigit()]
                
                if not ids:
                    await event.respond("❌ Nenhum ID válido identificado. Tente novamente ou /cancel.")
                    return

                teleshare.session_storage.delete_scheduled_messages_bulk(ids)
                
                await event.respond(f"✅ **{len(ids)} agendamentos processados para exclusão!**", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"❌ Erro: {e}\nCertifique-se de enviar apenas números separados por vírgula.", buttons=get_back_button(b"menu_sched"))
            return

    # -------------------------------------------------------------------------
    # 3. COMANDOS DE TEXTO LEGADOS
    # -------------------------------------------------------------------------
    
    @client.on(events.NewMessage(pattern='/start'))
    async def start_command(event):
        user_states.pop(event.sender_id, None)
        await event.respond("🤖 **Bem-vindo ao TeleShare**\nEscolha uma opção:", buttons=get_main_menu())

    @client.on(events.NewMessage(pattern='/help'))
    async def help_command(event):
        await event.respond(
            "**🤖 Ajuda TeleShare**\n\n"
            "Todo o gerenciamento é feito via botões.\n"
            "Use `/start` para abrir o menu.\n\n"
            "**Dúvidas Comuns:**\n"
            "• Para agendar, crie primeiro um repasse.\n"
            "• Use os botões 'Voltar' para navegar.",
            buttons=get_back_button(b"menu_main")
        )

    @client.on(events.NewMessage(pattern='/connect'))
    async def connect_command_text(event):
        user_states[event.sender_id] = {"state": "waiting_phone", "teleshare": teleshare}
        await event.respond("📱 **Conectar Nova Conta**\nEnvie o número (Ex: 5511999999999):", buttons=get_back_button(b"menu_main"))

    @client.on(events.NewMessage(pattern='/schedule'))
    async def schedule_command_text(event):
        await event.respond("📅 **Agendamentos**", buttons=[
            [Button.inline("📋 Listar", b"sched_list"), Button.inline("➕ Novo", b"sched_add")],
            [Button.inline("🔙 Voltar", b"menu_main")]
        ])

    @client.on(events.NewMessage(pattern='/chats'))
    async def chats_command(event):
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == event.sender_id: phone = p; break
            except: continue
        
        if not phone:
            await event.respond("❌ Conecte uma conta primeiro.", buttons=get_main_menu())
            return
        
        msg = await event.respond("⏳ Buscando chats...")
        try:
            client = teleshare.clients[phone]
            dialogs = await client.get_dialogs()
            report = "**💬 Seus Chats e Canais:**\n\n"
            for d in dialogs:
                report += f"`{d.id}` - {d.name}\n"
            
            if len(report) > 4000:
                for i in range(0, len(report), 4000):
                    await event.respond(report[i:i+4000])
            else:
                await msg.edit(report, buttons=get_main_menu())
        except Exception as e:
            await msg.edit(f"Erro ao listar chats: {e}")

    @client.on(events.NewMessage(pattern='/config'))
    async def config_command(event):
        await event.respond("⚙️ Para configurar, escolha um Repasse:", buttons=[Button.inline("📋 Ir para Repasses", b"redir_list"), Button.inline("🔙 Voltar", b"menu_main")])

    @client.on(events.NewMessage(pattern='/backup'))
    async def backup_command(event):
        if await teleshare.backup_all_data():
            await event.respond("✅ Backup realizado e salvo com sucesso.")
        else:
            await event.respond("❌ Falha no backup.")

    @client.on(events.NewMessage(pattern='/schedule_list'))
    async def schedule_list_text(event):
        phone = None
        for p, c in teleshare.clients.items():
            if c.session.auth_key.key == client.session.auth_key.key: phone = p; break
        
        if not phone: return
        scheduled = teleshare.session_storage.get_scheduled_messages(phone)
        if not scheduled:
            await event.respond("📭 Nenhum agendamento.", buttons=get_back_button(b"menu_main"))
            return
        
        btns = [[Button.inline(f"🆔 {m['id']}", f"manage_sched:{m['id']}".encode())] for m in scheduled]
        await event.respond("📅 **Agendamentos:**", buttons=btns)