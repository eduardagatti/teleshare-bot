# handlers/commands.py
import logging
import os
import base64
import subprocess # Necessário para rodar o ffprobe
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
        # Comando para pegar dados em JSON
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
        
        # Tenta pegar duração do stream ou do container
        duration = float(stream.get('duration') or data.get('format', {}).get('duration', 0))
        
        # CORREÇÃO CRÍTICA DE ROTAÇÃO (O que causa a linha vertical)
        tags = stream.get('tags', {})
        rotate = int(tags.get('rotate', 0))
        if rotate in [90, 270]:
            width, height = height, width # Inverte se for vídeo em pé gravado de lado
            
        return DocumentAttributeVideo(
            duration=int(duration),
            w=width,
            h=height,
            supports_streaming=True # Resolve a tela preta
        )
    except Exception as e:
        logging.error(f"Erro ao extrair metadados com ffmpeg: {e}")
        return None

# Funções auxiliares para menus
def get_main_menu():
    return [
        [Button.inline("📱 Conectar Conta", b"menu_connect"), Button.inline("🔄 Repasses", b"menu_redir")],
        [Button.inline("📅 Agendamentos", b"menu_sched"), Button.inline("⚙️ Configurações", b"menu_config")],
        [Button.inline("❓ Ajuda", b"menu_help"), Button.inline("💾 Backup", b"menu_backup")]
    ]

async def setup_command_handlers(client, storage, teleshare):

    # --- GERENCIADOR DE CALLBACKS (BOTÕES) ---
    @client.on(events.CallbackQuery)
    async def callback_handler(event):
        data = event.data.decode('utf-8')
        user_id = event.sender_id

        # Busca o telefone do usuário conectado
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == user_id:
                    phone = p
                    break
            except: continue

        if data == "menu_main":
            await event.edit("🏠 **Menu Principal**\nEscolha uma opção abaixo:", buttons=get_main_menu())

        elif data == "menu_connect":
            await event.delete()
            await connect_command(event)

        elif data == "menu_redir":
            await event.edit("🔄 **Gerenciamento de Repasses**", buttons=[
                [Button.inline("➕ Novo Repasse", b"redir_add"), Button.inline("📋 Listar Todos", b"redir_list")],
                [Button.inline("⬅️ Voltar", b"menu_main")]
            ])

        elif data == "redir_list":
            if not phone:
                await event.answer("❌ Conecte uma conta primeiro!", alert=True)
                return
            redirections = storage.get_redirections(phone)
            if not redirections:
                await event.edit("Você não tem redirecionamentos configurados.", buttons=[Button.inline("⬅️ Voltar", b"menu_redir")])
                return
            
            res = "**Seus redirecionamentos:**\n"
            for rid, config in redirections.items():
                status = "✅ Ativo" if config.get("active", True) else "❌ Inativo"
                res += f"\n• **{rid}** ({status})"
            
            await event.edit(res, buttons=[Button.inline("⬅️ Voltar", b"menu_redir")])

        elif data == "redir_add":
            await event.delete()
            await event.respond("Digite o **NOME** para o novo redirecionamento (ex: VIP):")
            user_states[user_id] = {"state": "waiting_redir_name_entry", "phone": phone}

        elif data == "menu_sched":
            await event.edit("📅 **Agendamentos**", buttons=[
                [Button.inline("📝 Novo Agendamento", b"sched_add"), Button.inline("📋 Listar", b"sched_list")],
                [Button.inline("⬅️ Voltar", b"menu_main")]
            ])

        elif data == "sched_list":
            await event.delete()
            await schedule_list_command(event)

        elif data == "sched_add":
            await event.delete()
            await schedule_command(event)

        elif data == "menu_config":
            await event.delete()
            await config_command(event)

        elif data == "menu_help":
            await event.delete()
            await help_command(event)

        elif data == "menu_backup":
            await event.answer("Iniciando backup...")
            await backup_command(event)

    # --- GERENCIADOR DE MENSAGENS (ESTADOS) ---
    @client.on(events.NewMessage)
    async def process_state_messages(event):
        user_id = event.sender_id
        if user_id not in user_states:
            return
        state = user_states[user_id]
        message = event.message.text

        # Estado intermediário para capturar o nome via botões
        if state["state"] == "waiting_redir_name_entry":
            user_states[user_id].update({
                "state": "waiting_sources_destinations",
                "redirection_id": message,
                "is_edit": False
            })
            await event.respond(f"🆕 Criando `{message}`. Envie as IDs:\n`FONTE1,FONTE2 - DESTINO1,DESTINO2`")
            return

        if state["state"] == "waiting_phone":
            phone = validate_phone_number(message)
            if phone:
                try:
                    result = await state["teleshare"].start_client(phone)
                    if result is True:
                        await event.respond(f"Conexão bem-sucedida para {phone}!", buttons=get_main_menu())
                        del user_states[user_id]
                    elif result:
                        await event.respond(
                            f"Um código foi enviado para {phone}.\nEnvie aqui com o prefixo 'aa' (ex.: aa12345)."
                        )
                        user_states[user_id] = {
                            "state": "waiting_auth",
                            "teleshare": state["teleshare"],
                            "client": result,
                            "phone": phone,
                            "attempts": 0
                        }
                    else:
                        await event.respond(f"Erro ao conectar {phone}. Tente novamente com /connect.")
                except Exception as e:
                    await event.respond(f"Erro: {str(e)}")
            else:
                await event.respond("Número inválido. Formato: 5511987654321")
            return

        if state["state"] == "waiting_auth":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond("Máximo de tentativas. Use /connect novamente.")
                    await state["client"].disconnect()
                    del user_states[user_id]
                    return
                code = message.strip()
                if code.lower().startswith("aa"):
                    code = code[2:]
                await state["client"].sign_in(state["phone"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Conectado!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if isinstance(e, SessionPasswordNeededError):
                    await event.respond("Sua conta tem 2FA. Envie a senha com o prefixo 'aa' (ex.: aa1234).")
                    user_states[user_id]["state"] = "waiting_2fa"
                    return
                await event.respond(f"Erro: {str(e)}")
            return

        if state["state"] == "waiting_2fa":
            try:
                password = message.strip()
                if password.lower().startswith("aa"):
                    password = password[2:]
                await state["client"].sign_in(password=password)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"✅ Conectado com 2FA!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"Erro 2FA: {str(e)}")
            return

        if state["state"] == "waiting_sources_destinations":
            if message.startswith('/'): return
            try:
                parts = message.split('-')
                if len(parts) != 2: raise ValueError("Formato inválido")
                sources = [s.strip() for s in parts[0].split(',')]
                destinations = [d.strip() for d in parts[1].split(',')]
                corrected_sources = [f"-{s}" if not s.startswith('-') and s.isdigit() else s for s in sources]
                corrected_destinations = [f"-{d}" if not d.startswith('-') and d.isdigit() else d for d in destinations]
                
                if state.get("is_edit"):
                    storage.update_redirection_channels(state["phone"], state["redirection_id"], corrected_sources, corrected_destinations)
                    await event.respond(f"✅ Repasse `{state['redirection_id']}` atualizado!", buttons=get_main_menu())
                else:
                    storage.add_redirection(state["phone"], state["redirection_id"], corrected_sources, corrected_destinations)
                    await event.respond(f"✅ Repasse `{state['redirection_id']}` criado!", buttons=get_main_menu())
                del user_states[user_id]
            except Exception as e:
                await event.respond(f"Erro: {str(e)}\nUse: FONTE - DESTINO")
            return

        if state["state"] == "configuring_filters":
            if message.lower() == '/done':
                storage.update_redirection_filters(state["phone"], state["redirection_id"], state["filters"])
                await event.respond(f"Filtros de `{state['redirection_id']}` salvos.", buttons=get_main_menu())
                del user_states[user_id]
                return
            try:
                parts = message.lower().split()
                filter_type = parts[0]
                status = parts[1] == "on"
                state["filters"][filter_type] = status
                await event.respond(f"'{filter_type}' agora é {'ignorado' if status else 'permitido'}.")
            except:
                await event.respond("Use: tipo on/off (ex: text on)")
            return

        if state["state"] == "configuring_whitelist":
            if message.lower() == '/done':
                storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"])
                await event.respond("Whitelist salva.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["whitelist"] = []
                await event.respond("Limpo. Adicione ou envie /done.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["whitelist"].extend(words)
            await event.respond(f"Adicionadas {len(words)} palavras.")
            return

        if state["state"] == "configuring_blacklist":
            if message.lower() == '/done':
                storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"])
                await event.respond("Blacklist salva.", buttons=get_main_menu())
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["blacklist"] = []
                await event.respond("Limpo. Adicione ou envie /done.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["blacklist"].extend(words)
            await event.respond(f"Adicionadas {len(words)} palavras.")
            return

        if state["state"] == "configuring_watermark":
            if message.lower() == '/done':
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                storage.update_redirection_transformations(state["phone"], state["redirection_id"], {})
                await event.respond("Removida.")
                del user_states[user_id]
                return
            redirection = storage.get_redirection(state["phone"], state["redirection_id"])
            if redirection:
                transformations = redirection.get("transformations", {}).copy()
                transformations["watermark"] = message
                storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations)
                await event.respond(f"Marca d'água definida: {message}", buttons=get_main_menu())
            del user_states[user_id]
            return

        if state["state"] == "configuring_transforms":
            if message.lower() == '/done':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection:
                    transformations = redirection.get("transformations", {}).copy()
                    transformations["text"] = state["transformations"]
                    storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations)
                    await event.respond("Transformações salvas.", buttons=get_main_menu())
                del user_states[user_id]
                return
            # (Lógica de transformações de texto - replacements/format...)
            try:
                if "→" in message or "->" in message:
                    parts = message.replace("->", "→").split("→")
                    state["transformations"].setdefault("replacements", []).append((parts[0].strip(), parts[1].strip()))
                    await event.respond(f"Adicionado: {parts[0]} → {parts[1]}")
                elif message.lower().startswith("formato"):
                    state["transformations"]["format"] = message[7:].strip()
                    await event.respond("Formato definido.")
            except:
                await event.respond("Erro no formato.")
            return

        if state["state"] == "waiting_schedule_redirections":
            if message.lower() == '/done':
                del user_states[user_id]
                return
            try:
                redirection_ids = [r.strip() for r in message.split(',')]
                state["redirection_ids"] = redirection_ids
                await event.respond("Tipo: `once DD/MM/YYYY HH:MM` ou `daily HH:MM`")
                user_states[user_id]["state"] = "waiting_schedule_type"
            except:
                await event.respond("Sistemas inválidos.")
            return

        if state["state"] == "waiting_schedule_type":
            try:
                parts = message.lower().split()
                schedule_type = parts[0]
                rondonia_tz = gettz("America/Porto_Velho")
                if schedule_type == "once":
                    dt = datetime.strptime(f"{parts[1]} {parts[2]}", "%d/%m/%Y %H:%M").replace(tzinfo=rondonia_tz)
                    state.update({"schedule_type": "once", "schedule_time": dt.astimezone(timezone.utc), "daily_time": None})
                elif schedule_type == "daily":
                    state.update({"schedule_type": "daily", "daily_time": datetime.strptime(parts[1], "%H:%M").time(), "schedule_time": None})
                
                await event.respond("Envie o conteúdo e finalize com /done")
                user_states[user_id]["state"] = "waiting_schedule_message"
                user_states[user_id]["message_data"] = {"text": "", "media": [], "buttons": [], "entities": []}
            except:
                await event.respond("Erro no formato da data/hora.")
            return

        if state["state"] == "waiting_schedule_message":
            if message.lower() == '/done':
                teleshare.session_storage.save_scheduled_message(
                    state["phone"], state["redirection_ids"], state["message_data"],
                    state["schedule_type"], state["schedule_time"], state["daily_time"]
                )
                await event.respond("✅ Agendado!", buttons=get_main_menu())
                del user_states[user_id]
                return

            if event.message.text:
                state["message_data"]["text"] = event.message.raw_text
                # Captura entidades (formatação)
                if event.message.entities:
                    ents = []
                    for ent in event.message.entities:
                        d = {"type": type(ent).__name__, "offset": ent.offset, "length": ent.length}
                        if hasattr(ent, "url"): d["url"] = ent.url
                        ents.append(d)
                    state["message_data"]["entities"] = ents
                await event.respond("Texto salvo. Envie mídias ou /done.")

            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                msg_temp = await event.respond("🔄 Salvando mídia...")
                try:
                    path = await event.message.download_media()
                    attrs = []
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        v_attr = extract_video_metadata(path)
                        if v_attr: attrs.append(v_attr)
                    
                    saved = await userbot.send_file('me', path, attributes=attrs, supports_streaming=True)
                    media = saved.media
                    cloud_data = {"type": "cloud_ref", "saved_source_chat": saved.chat_id, "saved_source_id": saved.id}
                    
                    if isinstance(media, types.MessageMediaPhoto):
                        cloud_data.update({"media_type": "photo", "id": media.photo.id, "access_hash": media.photo.access_hash, "file_reference": base64.b64encode(media.photo.file_reference).decode()})
                    elif isinstance(media, types.MessageMediaDocument):
                        cloud_data.update({"media_type": "document", "id": media.document.id, "access_hash": media.document.access_hash, "file_reference": base64.b64encode(media.document.file_reference).decode()})
                    
                    state["message_data"]["media"].append(cloud_data)
                    await msg_temp.edit("✅ Mídia adicionada.")
                    if os.path.exists(path): os.remove(path)
                except Exception as e:
                    await msg_temp.edit(f"❌ Erro: {e}")
            return

        if state["state"] == "waiting_schedule_edit_media":
            # (Lógica de edição similar à criação acima...)
            if message.lower() == '/done':
                teleshare.session_storage.update_scheduled_message_data(state["edit_id"], state["message_data"])
                await event.respond("✅ Editado!", buttons=get_main_menu())
                del user_states[user_id]
                return
            if event.message.text: state["message_data"]["text"] = event.message.raw_text
            # ... (Restante da lógica de mídia da edição)
            return

    # --- COMANDOS (MANTIDOS PARA BACKUP) ---
    @client.on(events.NewMessage(pattern='/start'))
    async def start_command(event):
        await event.respond("📱 **Bem-vindo ao TeleShare**\nEscolha uma opção:", buttons=get_main_menu())

    @client.on(events.NewMessage(pattern='/connect'))
    async def connect_command(event):
        user_id = event.sender_id
        await event.respond("📞 Digite seu número no formato internacional:\nEx: `5511987654321`")
        user_states[user_id] = {"state": "waiting_phone", "teleshare": teleshare}

    @client.on(events.NewMessage(pattern='/redirection'))
    async def redirection_command(event):
        msg = event.message.text.split()
        if len(msg) == 1:
            await callback_handler(events.CallbackQuery(event.original_update, data=b"menu_redir"))
            return
        # (Lógica legada de texto mantida para compatibilidade)
        phone = None
        for p, c in teleshare.clients.items():
            me = await c.get_me()
            if me.id == event.sender_id: phone = p; break
        
        action = msg[1].lower()
        if action == "list":
            redirections = storage.get_redirections(phone)
            res = "**Repasses:**\n"
            for rid, cfg in redirections.items(): res += f"- {rid}\n"
            await event.respond(res)

    @client.on(events.NewMessage(pattern='/help'))
    async def help_command(event):
        await event.respond(
            "**Guia Rápido:**\n\n"
            "• Use os botões do /start para navegar.\n"
            "• Ao conectar, envie o código com 'aa' (ex: aa12345).\n"
            "• No agendamento, envie mídias e finalize com `/done`.",
            buttons=[Button.inline("⬅️ Menu Inicial", b"menu_main")]
        )

    @client.on(events.NewMessage(pattern='/schedule_list'))
    async def schedule_list_command(event):
        phone = None
        for p, c in teleshare.clients.items():
            me = await c.get_me()
            if me.id == event.sender_id: phone = p; break
        
        scheduled = teleshare.session_storage.get_scheduled_messages(phone)
        if not scheduled:
            await event.respond("Nada agendado.")
            return
        
        res = "**📅 Agendamentos:**\n"
        for msg in scheduled:
            res += f"\n🆔 `{msg['id']}` | Tipo: {msg['schedule_type']}\nTexto: {msg['message_data'].get('text', '')[:30]}..."
        await event.respond(res, buttons=[Button.inline("⬅️ Voltar", b"menu_sched")])

    @client.on(events.NewMessage(pattern='/chats'))
    async def chats_command(event):
        phone = None
        for p, c in teleshare.clients.items():
            me = await c.get_me()
            if me.id == event.sender_id: phone = p; break
        
        if not phone: return
        userbot = teleshare.clients[phone]
        dialogs = await userbot.get_dialogs()
        res = "**Seus Chats (ID - Nome):**\n\n"
        for d in dialogs:
            res += f"`{d.id}` - {d.name}\n"
        
        if len(res) > 4000:
            for i in range(0, len(res), 4000): await event.respond(res[i:i+4000])
        else: await event.respond(res)

    @client.on(events.NewMessage(pattern='/config'))
    async def config_command(event):
        # (Lógica original de exibição de config...)
        await event.respond("Use /chats para ver seus IDs ou /redirection para gerenciar.", buttons=[Button.inline("⬅️ Menu", b"menu_main")])

    @client.on(events.NewMessage(pattern='/backup'))
    async def backup_command(event):
        success = await teleshare.backup_all_data()
        if success: await event.respond("✅ Backup concluído.")

    @client.on(events.NewMessage(pattern='/schedule'))
    async def schedule_command(event):
        phone = None
        for p, c in teleshare.clients.items():
            me = await c.get_me()
            if me.id == event.sender_id: phone = p; break
        
        redirs = storage.get_redirections(phone)
        if not redirs:
            await event.respond("Crie um repasse antes.")
            return
        
        await event.respond(f"Sistemas: `{', '.join(redirs.keys())}`\nEnvie os nomes separados por vírgula:")
        user_states[event.sender_id] = {"state": "waiting_schedule_redirections", "phone": phone, "teleshare": teleshare}