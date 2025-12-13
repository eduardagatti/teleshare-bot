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

async def setup_command_handlers(client, storage, teleshare):
    @client.on(events.NewMessage)
    async def process_state_messages(event):
        user_id = event.sender_id
        if user_id not in user_states:
            return
        state = user_states[user_id]
        message = event.message.text

        if state["state"] == "waiting_phone":
            phone = validate_phone_number(message)
            if phone:
                try:
                    result = await state["teleshare"].start_client(phone)
                    if result is True:
                        await event.respond(f"Conexão bem-sucedida para {phone} usando sessão salva!")
                        del user_states[user_id]
                    elif result:
                        await event.respond(
                            f"Um código de login foi enviado para {phone}. "
                            "Envie o código aqui em até 2 minutos, ou ele expirará. "
                            "Adicione o prefixo 'aa' antes do código (ex.: aa12345) para evitar bloqueios do Telegram.\n\n"
                            "Exemplo: Se o código for 12345, envie 'aa12345'.\n\n"
                            "Se não recebeu o código, use /connect novamente após 1 minuto."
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
                    if "AuthRestartError" in str(e):
                        await event.respond(
                            "O Telegram está enfrentando problemas internos. "
                            "Tente novamente com /connect para reiniciar o processo."
                        )
                    else:
                        await event.respond(f"Erro ao conectar {phone}: {str(e)}\nTente novamente com /connect.")
                    logger.error(f"Erro ao conectar {phone}: {e}")
            else:
                await event.respond(
                    "Número de telefone inválido. Tente novamente no formato internacional:\n"
                    "Exemplos: 5511987654321, 14155552671"
                )
            return

        if state["state"] == "waiting_auth":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond(
                        "Número máximo de tentativas atingido. "
                        "Use /connect novamente para reiniciar o processo e receber um novo código."
                    )
                    await state["client"].disconnect()
                    del user_states[user_id]
                    return
                code = message.strip()
                if code.lower().startswith("aa"):
                    code = code[2:]
                await state["client"].sign_in(state["phone"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"Conexão bem-sucedida para {state['phone']}!")
                logger.info(f"Cliente autenticado para {state['phone']}")
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if "confirmation code has expired" in str(e).lower():
                    await event.respond(
                        "O código expirou. "
                        "Use /connect novamente para receber um novo código."
                    )
                elif "phone code entered was invalid" in str(e).lower():
                    await event.respond(
                        "O código digitado é inválido. "
                        "Verifique se copiou o código correto, adicione o prefixo 'aa' (ex.: aa12345) e tente novamente. "
                        "Use /connect para receber um novo código, se necessário."
                    )
                elif isinstance(e, SessionPasswordNeededError):
                    await event.respond(
                        "Sua conta requer autenticação de dois fatores. "
                        "Envie sua senha de 2FA (senha de confirmação) aqui. "
                        "Adicione o prefixo 'aa' antes da senha, se necessário (ex.: aa1234).\n\n"
                        "Exemplo: Se sua senha de 2FA for '1234', envie 'aa1234'.\n\n"
                        "Se não souber a senha, verifique nas configurações de segurança do Telegram."
                    )
                    user_states[user_id] = {
                        "state": "waiting_2fa",
                        "client": state["client"],
                        "phone": state["phone"],
                        "teleshare": state["teleshare"],
                        "attempts": 0
                    }
                    return
                else:
                    await event.respond(
                        f"Erro ao validar autenticação: {str(e)}. "
                        "Tente novamente com /connect para receber um novo código."
                    )
                logger.error(f"Erro ao autenticar {state['phone']}: {e}")
                if "client" in state:
                    await state["client"].disconnect()
                del user_states[user_id]
            return

        if state["state"] == "waiting_2fa":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond(
                        "Número máximo de tentativas para a senha de 2FA atingido. "
                        "Use /connect novamente para reiniciar o processo."
                    )
                    await state["client"].disconnect()
                    del user_states[user_id]
                    return
                password = message.strip()
                if password.lower().startswith("aa"):
                    password = password[2:]
                await state["client"].sign_in(password=password)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await event.respond(f"Conexão bem-sucedida para {state['phone']} com 2FA!")
                logger.info(f"Cliente autenticado com 2FA para {state['phone']}")
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                await event.respond(
                    f"Erro ao validar senha de 2FA: {str(e)}. "
                    "Verifique sua senha de 2FA, adicione o prefixo 'aa' (ex.: aa1234) se necessário, ou tente novamente com /connect."
                )
                logger.error(f"Erro ao autenticar 2FA para {state['phone']}: {e}")
                await state["client"].disconnect()
                del user_states[user_id]
            return

        if state["state"] == "waiting_sources_destinations":
            logger.info(f"Processando mensagem para waiting_sources_destinations: '{message}'")
            if message.startswith('/redirection') or message.startswith('/chats'):
                return
            if message.startswith('/'):
                await event.respond("Operação cancelada.")
                del user_states[user_id]
                return
            try:
                parts = message.split('-')
                if len(parts) != 2:
                    raise ValueError("Formato inválido")
                sources = [s.strip() for s in parts[0].split(',')]
                destinations = [d.strip() for d in parts[1].split(',')]
                corrected_sources = [f"-{s}" if not s.startswith('-') and s.isdigit() else s for s in sources]
                corrected_destinations = [f"-{d}" if not d.startswith('-') and d.isdigit() else d for d in destinations]
                for s in corrected_sources:
                    if not s.lstrip('-').isdigit():
                        raise ValueError(f"ID de fonte inválido: {s}")
                for d in corrected_destinations:
                    if not d.lstrip('-').isdigit():
                        raise ValueError(f"ID de destino inválido: {d}")
                
                # LÓGICA DE EDIÇÃO VS ADIÇÃO
                if state.get("is_edit"):
                    if storage.update_redirection_channels(state["phone"], state["redirection_id"], corrected_sources, corrected_destinations):
                        await event.respond(
                            f"✅ Redirecionamento '{state['redirection_id']}' atualizado com sucesso!\n\n"
                            f"Novas Fontes: {', '.join(corrected_sources)}\n"
                            f"Novos Destinos: {', '.join(corrected_destinations)}\n\n"
                            "⚠️ As configurações de filtros e agendamentos foram mantidas."
                        )
                    else:
                        await event.respond(f"Erro ao atualizar redirecionamento '{state['redirection_id']}'.")
                else:
                    if storage.add_redirection(state["phone"], state["redirection_id"], corrected_sources, corrected_destinations):
                        await event.respond(
                            f"Redirecionamento '{state['redirection_id']}' adicionado com sucesso.\n\n"
                            f"Fontes: {', '.join(corrected_sources)}\n"
                            f"Destinos: {', '.join(corrected_destinations)}"
                        )
                    else:
                        await event.respond(f"Erro ao adicionar redirecionamento '{state['redirection_id']}'")
                
                del user_states[user_id]
            except Exception as e:
                await event.respond(
                    f"Erro ao processar entrada: {str(e)}\n\n"
                    "Formato esperado: FONTE1,FONTE2 - DESTINO1,DESTINO2\n"
                    "Exemplo: 123456789 - 987654321 (o sinal '-' será adicionado automaticamente para grupos)"
                )
            return

        if state["state"] == "configuring_filters":
            if message.lower() == '/done':
                if storage.update_redirection_filters(state["phone"], state["redirection_id"], state["filters"]):
                    await event.respond(f"Filtros para '{state['redirection_id']}' atualizados com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar filtros para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            try:
                parts = message.lower().split()
                if len(parts) != 2:
                    raise ValueError("Formato inválido")
                filter_type = parts[0]
                status = parts[1] == "on"
                if filter_type not in ["text", "photo", "video", "audio", "document", "sticker", "animation", "voice", "forward", "reply"]:
                    raise ValueError(f"Tipo de filtro inválido: {filter_type}")
                state["filters"][filter_type] = status
                status_text = "ignoradas" if status else "permitidas"
                await event.respond(f"Mensagens do tipo '{filter_type}' serão {status_text}.")
            except Exception as e:
                await event.respond(
                    f"Erro ao processar entrada: {str(e)}\n\n"
                    "Formato esperado: tipo on/off\n"
                    "Exemplo: text on"
                )
            return

        if state["state"] == "configuring_whitelist":
            if message.lower() == '/done':
                if storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"]):
                    await event.respond(f"Whitelist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar whitelist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["whitelist"] = []
                await event.respond("Whitelist limpa. Envie /done para salvar ou adicione novas palavras.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["whitelist"].extend(words)
            await event.respond(f"{len(words)} palavra(s) adicionada(s) à whitelist. Total: {len(state['whitelist'])}.\nEnvie /done para salvar.")
            return

        if state["state"] == "configuring_blacklist":
            if message.lower() == '/done':
                if storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"]):
                    await event.respond(f"Blacklist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar blacklist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                state["blacklist"] = []
                await event.respond("Blacklist limpa. Envie /done para salvar ou adicione novas palavras.")
                return
            words = [line.strip() for line in message.split('\n') if line.strip()]
            state["blacklist"].extend(words)
            await event.respond(f"{len(words)} palavra(s) adicionada(s) à blacklist. Total: {len(state['blacklist'])}.\nEnvie /done para salvar.")
            return

        if state["state"] == "configuring_watermark":
            if message.lower() == '/done':
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection and "transformations" in redirection:
                    transformations = redirection["transformations"].copy()
                    if "watermark" in transformations:
                        del transformations["watermark"]
                    storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations)
                await event.respond(f"Marca d'água removida de '{state['redirection_id']}'.")
                del user_states[user_id]
                return
            redirection = storage.get_redirection(state["phone"], state["redirection_id"])
            if redirection:
                transformations = redirection.get("transformations", {}).copy()
                transformations["watermark"] = message
                if storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations):
                    await event.respond(f"Marca d'água para '{state['redirection_id']}' definida como: {message}")
                else:
                    await event.respond(f"Erro ao definir marca d'água para '{state['redirection_id']}'")
            del user_states[user_id]
            return

        if state["state"] == "configuring_transforms":
            if message.lower() == '/done':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection:
                    transformations = redirection.get("transformations", {}).copy()
                    transformations["text"] = state["transformations"]
                    if storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations):
                        await event.respond(f"Transformações para '{state['redirection_id']}' atualizadas com sucesso.")
                    else:
                        await event.respond(f"Erro ao atualizar transformações para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if message.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection and "transformations" in redirection:
                    transformations = redirection["transformations"].copy()
                    if "text" in transformations:
                        del transformations["text"]
                    storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations)
                await event.respond(f"Transformações de texto removidas de '{state['redirection_id']}'.")
                del user_states[user_id]
                return
            try:
                if "→" in message or "->" in message:
                    message = message.replace("->", "→")
                    parts = message.split("→")
                    if len(parts) != 2:
                        raise ValueError("Formato inválido para substituição")
                    old_text = parts[0].strip()
                    new_text = parts[1].strip()
                    if (old_text.startswith('"') and old_text.endswith('"')) or \
                       (old_text.startswith("'") and old_text.endswith("'")):
                        old_text = old_text[1:-1]
                    if (new_text.startswith('"') and new_text.endswith('"')) or \
                       (new_text.startswith("'") and new_text.endswith("'")):
                        new_text = new_text[1:-1]
                    if "replacements" not in state["transformations"]:
                        state["transformations"]["replacements"] = []
                    state["transformations"]["replacements"].append((old_text, new_text))
                    await event.respond(f"Substituição adicionada: '{old_text}' → '{new_text}'")
                elif message.lower().startswith("formato"):
                    format_text = message[7:].strip()
                    if "[[Message.Text]]" not in format_text:
                        await event.respond("O formato deve conter '[[Message.Text]]' como placeholder.")
                        return
                    state["transformations"]["format"] = format_text
                    await event.respond(f"Formato definido para: {format_text}")
                else:
                    await event.respond(
                        "Formato não reconhecido. Use um dos seguintes formatos:\n\n"
                        "1. Para substituições: \"velho texto\" → \"novo texto\"\n"
                        "2. Para formato: formato [[Seu texto aqui]] [[Message.Text]] [[Mais texto]]\n"
                        "3. /clear para remover todas as transformações\n"
                        "4. /done para salvar"
                    )
            except Exception as e:
                await event.respond(f"Erro ao processar entrada: {str(e)}")
            return

        if state["state"] == "waiting_schedule_redirections":
            if message.lower() == '/done':
                await event.respond("Nenhum sistema de redirecionamento selecionado. Operação cancelada.")
                del user_states[user_id]
                return
            try:
                redirection_ids = [r.strip() for r in message.split(',')]
                redirections = storage.get_redirections(state["phone"])
                invalid_ids = [rid for rid in redirection_ids if rid not in redirections]
                if invalid_ids:
                    await event.respond(f"Sistemas de redirecionamento inválidos: {', '.join(invalid_ids)}")
                    return
                state["redirection_ids"] = redirection_ids
                await event.respond(
                    "Escolha o tipo de agendamento:\n\n"
                    "1. Uma vez (envie: once DD/MM/YYYY HH:MM)\n"
                    "2. Diário (envie: daily HH:MM)\n\n"
                    "Exemplo: once 20/05/2025 14:00 ou daily 15:00"
                )
                user_states[user_id]["state"] = "waiting_schedule_type"
            except Exception as e:
                await event.respond(f"Erro ao processar sistemas de redirecionamento: {str(e)}")
            return

        if state["state"] == "waiting_schedule_type":
            try:
                message = message.strip().replace('|', '')
                parts = message.lower().split()
                logger.debug(f"Processando mensagem: '{message}', partes: {parts}")
                if len(parts) < 2:
                    raise ValueError("Formato inválido: falta data ou hora")
                schedule_type = parts[0]
                rondonia_tz = gettz("America/Porto_Velho")
                if schedule_type == "once":
                    if len(parts) != 3:
                        raise ValueError("Formato inválido para agendamento único. Use: once DD/MM/YYYY HH:MM")
                    date_str = parts[1]
                    time_str = parts[2]
                    schedule_time = datetime.strptime(f"{date_str} {time_str}", "%d/%m/%Y %H:%M")
                    if schedule_time.tzinfo is None:
                        schedule_time = schedule_time.replace(tzinfo=rondonia_tz)
                    schedule_time_utc = schedule_time.astimezone(timezone.utc)
                    schedule_time_rondonia = schedule_time_utc.astimezone(rondonia_tz)
                    state["schedule_type"] = "once"
                    state["schedule_time"] = schedule_time_utc
                    state["daily_time"] = None
                    time_display = schedule_time_rondonia.strftime('%d/%m/%Y %H:%M')
                    time_zone_display = "Rondônia (UTC-4)"
                elif schedule_type == "daily":
                    if len(parts) != 2:
                        raise ValueError("Formato inválido para agendamento diário. Use: daily HH:MM")
                    time_str = parts[1]
                    daily_time = datetime.strptime(time_str, "%H:%M").time()
                    state["schedule_type"] = "daily"
                    state["schedule_time"] = None
                    state["daily_time"] = daily_time
                    time_display = daily_time.strftime('%H:%M')
                    time_zone_display = "Rondônia (UTC-4)"
                else:
                    raise ValueError("Tipo de agendamento inválido. Use 'once' ou 'daily'.")
                
                await event.respond(
                    f"Tipo de agendamento '{schedule_type}' salvo. Horário: {time_display} {time_zone_display}.\n\n"
                    "Envie a mensagem a ser agendada (texto, imagem, vídeo, etc.).\n"
                    "Para múltiplas mídias, envie-as em sequência e finalize com /done.\n\n"
                    "💡 **Dica de Links:** Se quiser adicionar links/botões, use o formato:\n"
                    "`[[Texto do Botão | link.com]]`\n"
                    "Pode colocar quantos quiser, em qualquer lugar do texto!"
                )
                user_states[user_id]["state"] = "waiting_schedule_message"
                user_states[user_id]["message_data"] = {"text": "", "media": [], "buttons": [], "entities": []}
            except Exception as e:
                logger.error(f"Erro ao processar tipo de agendamento: {str(e)}")
                await event.respond(
                    f"Erro ao processar tipo de agendamento: {str(e)}\n\n"
                    "Formato esperado:\n"
                    "- once DD/MM/YYYY HH:MM (ex.: once 20/05/2025 14:00)\n"
                    "- daily HH:MM (ex.: daily 15:00)"
                )
            return

        if state["state"] == "waiting_schedule_message":
            if message.lower() == '/done':
                if not state["message_data"]["text"] and not state["message_data"]["media"]:
                    await event.respond("Nenhuma mensagem ou mídia fornecida. Operação cancelada.")
                    del user_states[user_id]
                    return
                
                scheduled_id = teleshare.session_storage.save_scheduled_message(
                    state["phone"],
                    state["redirection_ids"],
                    state["message_data"],
                    state["schedule_type"],
                    state["schedule_time"],
                    state["daily_time"]
                )
                if scheduled_id:
                    rondonia_tz = gettz("America/Porto_Velho")
                    if state["schedule_type"] == "once":
                        schedule_time_rondonia = state["schedule_time"].astimezone(rondonia_tz)
                        time_str = schedule_time_rondonia.strftime('%d/%m/%Y %H:%M Rondônia (UTC-4)')
                    else:
                        time_str = state["daily_time"].strftime('%H:%M Rondônia (UTC-4)')
                    await event.respond(f"Mensagem agendada com sucesso! ID: {scheduled_id}, Horário: {time_str}")
                else:
                    await event.respond("Erro ao salvar mensagem agendada.")
                del user_states[user_id]
                return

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
                    logger.info(f"Capturadas {len(serialized_entities)} entidades da mensagem agendada.")

                await event.respond("Texto (e emojis/formatação) salvo. Envie mídias se houver, ou /done para finalizar.")
            
            # --- ESTRATÉGIA "SAVED MESSAGES" COM ATRIBUTOS ---
            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                if not userbot:
                    await event.respond("❌ Erro: Seu Userbot não está conectado. Use /connect primeiro.")
                    return

                msg_temp = await event.respond("🔄 Processando mídia para a nuvem do seu Userbot...")
                
                try:
                    # 1. Baixar temporariamente
                    temp_path = await event.message.download_media()
                    
                    # --- LÓGICA DE METADADOS (IGUAL AO AGENDAMENTO) ---
                    upload_attributes = []
                    # Verifica se é vídeo para extrair dados corretos com FFmpeg
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        video_attr = extract_video_metadata(temp_path)
                        if video_attr:
                            upload_attributes.append(video_attr)
                        else:
                            # Fallback
                            if hasattr(event.message, 'document') and hasattr(event.message.document, 'attributes'):
                                upload_attributes.extend(event.message.document.attributes)
                    else:
                        # Outros arquivos
                        if hasattr(event.message, 'document') and hasattr(event.message.document, 'attributes'):
                             upload_attributes.extend(event.message.document.attributes)
                    # --------------------------------------------------

                    # 2. Envia para a nuvem com os atributos corrigidos
                    saved_msg = await userbot.send_file(
                        'me', 
                        temp_path, 
                        caption="Mídia de Agendamento - Não Apagar", 
                        attributes=upload_attributes, 
                        supports_streaming=True
                    )

                    # 3. Processa o retorno para salvar no JSON
                    media = saved_msg.media
                    saved_cloud_media = None
                    
                    # --- ATUALIZAÇÃO PARA CANAL COFRE (Refresh Token) ---
                    source_chat = saved_msg.chat_id
                    source_msg_id = saved_msg.id
                    # ----------------------------------------------------
                    
                    if isinstance(media, types.MessageMediaPhoto):
                        saved_cloud_media = {
                            "type": "cloud_ref",
                            "media_type": "photo",
                            "id": media.photo.id,
                            "access_hash": media.photo.access_hash,
                            "file_reference": base64.b64encode(media.photo.file_reference).decode('utf-8'),
                            "saved_source_chat": source_chat, # Novo campo
                            "saved_source_id": source_msg_id  # Novo campo
                        }
                    elif isinstance(media, types.MessageMediaDocument):
                        attributes_list = []
                        if hasattr(media.document, 'attributes'):
                            for attr in media.document.attributes:
                                if isinstance(attr, types.DocumentAttributeVideo):
                                    attributes_list.append({
                                        "type": "video",
                                        "duration": attr.duration,
                                        "w": attr.w,
                                        "h": attr.h,
                                        "round_message": attr.round_message,
                                        "supports_streaming": attr.supports_streaming
                                    })
                                elif isinstance(attr, types.DocumentAttributeAudio):
                                    attributes_list.append({
                                        "type": "audio",
                                        "duration": attr.duration,
                                        "title": attr.title,
                                        "performer": attr.performer
                                    })

                        saved_cloud_media = {
                            "type": "cloud_ref",
                            "media_type": "document",
                            "id": media.document.id,
                            "access_hash": media.document.access_hash,
                            "file_reference": base64.b64encode(media.document.file_reference).decode('utf-8'),
                            "attributes": attributes_list,
                            "saved_source_chat": source_chat, # Novo campo
                            "saved_source_id": source_msg_id  # Novo campo
                        }
                        
                    if saved_cloud_media:
                        state["message_data"]["media"].append(saved_cloud_media)
                        await msg_temp.edit(f"✅ Mídia salva na nuvem com metadados! Total: {len(state['message_data']['media'])}.")
                    
                    if os.path.exists(temp_path):
                        os.remove(temp_path) 
                    
                except Exception as e:
                    logger.error(f"Erro ao salvar mídia do agendamento: {e}")
                    await msg_temp.edit(f"❌ Erro ao salvar mídia: {str(e)}")
                    if 'temp_path' in locals() and os.path.exists(temp_path):
                        os.remove(temp_path)
            return

        # --- COMANDO DE EDIÇÃO (COM A MESMA LÓGICA DE ATRIBUTOS E CANAL COFRE) ---
        if state["state"] == "waiting_schedule_edit_media":
            if message.lower() == '/done':
                # Salva as alterações
                if teleshare.session_storage.update_scheduled_message_data(state["edit_id"], state["message_data"]):
                    await event.respond(f"✅ Agendamento ID {state['edit_id']} atualizado com sucesso!")
                else:
                    await event.respond(f"❌ Erro ao atualizar agendamento ID {state['edit_id']}.")
                del user_states[user_id]
                return

            if event.message.text:
                state["message_data"]["text"] = event.message.raw_text
                # Logica de entidades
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

                await event.respond("Novo texto salvo. Envie as novas mídias ou /done para finalizar.")

            if event.message.media:
                userbot = state["teleshare"].clients.get(state["phone"])
                if not userbot:
                    await event.respond("❌ Erro: Userbot desconectado.")
                    return

                msg_temp = await event.respond("🔄 Atualizando mídia na nuvem...")
                try:
                    # 1. Baixar temporariamente
                    temp_path = await event.message.download_media()
                    
                    # --- LÓGICA DE METADADOS ---
                    upload_attributes = []
                    if event.message.file and event.message.file.mime_type.startswith('video/'):
                        video_attr = extract_video_metadata(temp_path)
                        if video_attr:
                            upload_attributes.append(video_attr)
                        else:
                            if hasattr(event.message, 'document') and hasattr(event.message.document, 'attributes'):
                                upload_attributes.extend(event.message.document.attributes)
                    else:
                        if hasattr(event.message, 'document') and hasattr(event.message.document, 'attributes'):
                             upload_attributes.extend(event.message.document.attributes)

                    # 2. Envia para a nuvem
                    saved_msg = await userbot.send_file(
                        'me', 
                        temp_path, 
                        caption=f"Mídia Editada ID {state.get('edit_id', 'Unknown')}",
                        attributes=upload_attributes,
                        supports_streaming=True
                    )

                    # 3. Processa o retorno para salvar no JSON
                    media = saved_msg.media
                    saved_cloud_media = None
                    
                    # --- ATUALIZAÇÃO PARA CANAL COFRE (Refresh Token) ---
                    source_chat = saved_msg.chat_id
                    source_msg_id = saved_msg.id
                    # ----------------------------------------------------
                    
                    if isinstance(media, types.MessageMediaPhoto):
                        saved_cloud_media = {
                            "type": "cloud_ref",
                            "media_type": "photo",
                            "id": media.photo.id,
                            "access_hash": media.photo.access_hash,
                            "file_reference": base64.b64encode(media.photo.file_reference).decode('utf-8'),
                            "saved_source_chat": source_chat, # Novo campo
                            "saved_source_id": source_msg_id  # Novo campo
                        }
                    elif isinstance(media, types.MessageMediaDocument):
                        attributes_list = []
                        if hasattr(media.document, 'attributes'):
                            for attr in media.document.attributes:
                                if isinstance(attr, types.DocumentAttributeVideo):
                                    attributes_list.append({
                                        "type": "video",
                                        "duration": attr.duration,
                                        "w": attr.w,
                                        "h": attr.h,
                                        "round_message": attr.round_message,
                                        "supports_streaming": attr.supports_streaming
                                    })
                                elif isinstance(attr, types.DocumentAttributeAudio):
                                    attributes_list.append({
                                        "type": "audio",
                                        "duration": attr.duration,
                                        "title": attr.title,
                                        "performer": attr.performer
                                    })

                        saved_cloud_media = {
                            "type": "cloud_ref",
                            "media_type": "document",
                            "id": media.document.id,
                            "access_hash": media.document.access_hash,
                            "file_reference": base64.b64encode(media.document.file_reference).decode('utf-8'),
                            "attributes": attributes_list,
                            "saved_source_chat": source_chat, # Novo campo
                            "saved_source_id": source_msg_id  # Novo campo
                        }
                        
                    if saved_cloud_media:
                        # Substitui a lista de mídia antiga pela nova
                        state["message_data"]["media"] = [saved_cloud_media]
                        await msg_temp.edit(f"✅ Mídia atualizada com sucesso!")
                    
                    if os.path.exists(temp_path):
                        os.remove(temp_path)

                except Exception as e:
                    logger.error(f"Erro na edição de mídia: {e}")
                    await msg_temp.edit(f"❌ Erro: {str(e)}")
                    if 'temp_path' in locals() and os.path.exists(temp_path):
                        os.remove(temp_path)
            return

    @client.on(events.NewMessage(pattern='/start'))
    async def start_command(event):
        await event.respond(
            "Bem-vindo ao TeleShare! 📱\n\n"
            "Este bot permite configurar redirecionamentos automáticos e agendamentos.\n\n"
            "Use /help para ver a lista de comandos disponíveis."
        )

    @client.on(events.NewMessage(pattern='/schedule_list'))
    async def schedule_list_command(event):
        user_id = event.sender_id
        phone = None
        for p, c in teleshare.clients.items():
            if c.session.auth_key.key == client.session.auth_key.key:
                phone = p
                break
        if not phone:
            await event.respond("Você precisa estar conectado para listar mensagens agendadas. Use /connect para se conectar.")
            return
        scheduled = teleshare.session_storage.get_scheduled_messages(phone)
        if not scheduled:
            await event.respond("Nenhuma mensagem agendada encontrada.")
            return
        rondonia_tz = gettz("America/Porto_Velho")
        response = "Mensagens agendadas:\n\n"
        for msg in scheduled:
            time_str = ""
            if msg["schedule_type"] == "once" and msg["schedule_time"]:
                schedule_time_rondonia = msg["schedule_time"].astimezone(rondonia_tz)
                time_str = schedule_time_rondonia.strftime('%d/%m/%Y %H:%M Rondônia (UTC-4)')
            elif msg["schedule_type"] == "daily" and msg["daily_time"]:
                time_str = msg["daily_time"].strftime('%H:%M Rondônia (UTC-4)')
            
            text_preview = msg['message_data'].get('text', '')[:50] + "..." if len(msg['message_data'].get('text', '')) > 50 else msg['message_data'].get('text', '')
            
            response += (f"ID: {msg['id']}\n"
                         f"Tipo: {msg['schedule_type']}\n"
                         f"Horário: {time_str}\n"
                         f"Redirecionamentos: {', '.join(msg['redirection_ids'])}\n"
                         f"Texto: {text_preview}\n"
                         f"Mídias: {len(msg['message_data'].get('media', []))}\n"
                         f"Ativa: {'Sim' if msg['active'] else 'Não'}\n\n")
        await event.respond(response)

    @client.on(events.NewMessage(pattern='/schedule_remove'))
    async def schedule_remove_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond("**Uso do comando schedule_remove:**\n\n/schedule_remove <ID> - Remover mensagem agendada")
            return
        try:
            scheduled_id = int(msg[1])
            if teleshare.session_storage.delete_scheduled_message(scheduled_id):
                await event.respond(f"Mensagem agendada ID {scheduled_id} removida com sucesso.")
            else:
                await event.respond(f"Erro ao remover mensagem agendada ID {scheduled_id}.")
        except Exception as e:
            await event.respond(f"Erro ao processar comando: {str(e)}")

    @client.on(events.NewMessage(pattern='/help'))
    async def help_command(event):
        help_text = (
            "**Comandos disponíveis no TeleShare:**\n\n"
            "/connect - Conectar uma conta do Telegram\n"
            "/redirection - Gerenciar redirecionamentos\n"
            "/filters - Configurar filtros de mensagem\n"
            "/transform - Configurar transformações de mensagem\n"
            "/whitelist - Configurar lista de palavras permitidas\n"
            "/blacklist - Configurar lista de palavras bloqueadas\n"
            "/watermark - Configurar marca d'água para imagens\n"
            "/schedule - Agendar mensagens\n"
            "/schedule_edit <ID> - Editar mensagem agendada\n"
            "/schedule_list - Listar mensagens agendadas\n"
            "/schedule_remove - Remover mensagem agendada\n"
            "/config - Ver configurações atuais\n"
            "/chats - Listar chats disponíveis\n"
        )
        await event.respond(help_text)

    @client.on(events.NewMessage(pattern='/connect'))
    async def connect_command(event):
        user_id = event.sender_id
        if user_id in user_states:
            if "client" in user_states[user_id]:
                try:
                    await user_states[user_id]["client"].disconnect()
                except Exception as e:
                    logger.error(f"Erro ao desconectar cliente pendente: {e}")
            del user_states[user_id]
        await event.respond(
            "Para conectar uma conta ao TeleShare, digite seu número de telefone no formato internacional:\n\n"
            "**Exemplos:**\n"
            "- 5511987654321 (Brasil)\n"
            "- 14155552671 (EUA)\n"
            "- 447911123456 (Reino Unido)\n\n"
            "- Comece com o código do país (sem o +)\n"
            "- Seguido do número completo (sem espaços, traços ou parênteses)\n\n"
            "Dica: Para evitar bloqueios do Telegram, ao receber o código ou senha de 2FA, envie-os com o prefixo 'aa' (ex.: aa12345 para o código ou aa1234 para a senha de 2FA)."
        )
        user_states[user_id] = {"state": "waiting_phone", "teleshare": teleshare}

    @client.on(events.NewMessage(pattern='/redirection'))
    async def redirection_command(event):
        msg = event.message.text.split()
        if len(msg) == 1:
            await event.respond(
                "**Uso do comando redirection:**\n\n"
                "/redirection add <nome> - Adicionar novo redirecionamento\n"
                "/redirection edit <nome> - Editar fontes/destinos existentes\n"
                "/redirection remove <nome> - Remover redirecionamento\n"
                "/redirection list - Listar redirecionamentos\n"
                "/redirection status <nome> <on|off> - Ativar/desativar redirecionamento"
            )
            return
        
        if len(msg) >= 2:
            action = msg[1].lower()
            phone = None
            for p in teleshare.clients.keys():
                me = await teleshare.clients[p].get_me()
                if me.id == event.sender_id:
                    phone = p
                    break
            
            if action == "list":
                redirections = storage.get_redirections(phone)
                if not redirections:
                    await event.respond("Você não tem redirecionamentos configurados ou não está conectado.")
                    return
                response = "**Seus redirecionamentos:**\n\n"
                for redir_id, config in redirections.items():
                    status = "✅ Ativo" if config.get("active", True) else "❌ Inativo"
                    sources = ", ".join(config.get("sources", []))
                    destinations = ", ".join(config.get("destinations", []))
                    response += f"**{redir_id}** - {status}\nFontes: {sources}\nDestinos: {destinations}\n\n"
                await event.respond(response)
                return

            if action == "add" and len(msg) >= 3:
                if not phone:
                    await event.respond("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                redirections = storage.get_redirections(phone)
                if redirections and redirection_id in redirections:
                    await event.respond(f"Já existe um redirecionamento com o nome '{redirection_id}'. Use '/redirection edit {redirection_id}' para alterar.")
                    return
                
                await event.respond(
                    f"🆕 **Criando Repasse '{redirection_id}':**\n\n"
                    "Envie as IDs de fonte e destino no formato:\n"
                    "FONTE1,FONTE2 - DESTINO1,DESTINO2\n\n"
                    "Use /chats para listar as IDs disponíveis."
                )
                user_id = event.sender_id
                user_states[user_id] = {
                    "state": "waiting_sources_destinations",
                    "redirection_id": redirection_id,
                    "phone": phone,
                    "is_edit": False 
                }
                return

            if action == "edit" and len(msg) >= 3:
                if not phone:
                    await event.respond("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                redirections = storage.get_redirections(phone)
                
                if not redirections or redirection_id not in redirections:
                    await event.respond(f"❌ Não existe um redirecionamento chamado '{redirection_id}'. Use 'add' para criar.")
                    return

                current_config = redirections[redirection_id]
                current_sources = ", ".join(current_config.get("sources", []))
                current_dests = ", ".join(current_config.get("destinations", []))
                
                await event.respond(
                    f"✏️ **Editando Repasse '{redirection_id}':**\n\n"
                    f"Atual Fontes: {current_sources}\n"
                    f"Atual Destinos: {current_dests}\n\n"
                    "Envie a **NOVA** configuração completa de fontes e destinos:\n"
                    "FONTE1,FONTE2 - DESTINO1,DESTINO2\n\n"
                    "💡 Dica: Copie os IDs atuais acima e adicione/remova o que desejar."
                )
                user_id = event.sender_id
                user_states[user_id] = {
                    "state": "waiting_sources_destinations",
                    "redirection_id": redirection_id,
                    "phone": phone,
                    "is_edit": True 
                }
                return

            if action == "remove" and len(msg) >= 3:
                if not phone:
                    await event.respond("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                if storage.remove_redirection(phone, redirection_id):
                    await event.respond(f"Redirecionamento '{redirection_id}' removido com sucesso.")
                else:
                    await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
                return

            if action == "status" and len(msg) >= 4:
                if not phone:
                    await event.respond("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                status = msg[3].lower() == "on"
                if storage.set_redirection_active(phone, redirection_id, status):
                    status_text = "ativado" if status else "desativado"
                    await event.respond(f"Redirecionamento '{redirection_id}' {status_text} com sucesso.")
                else:
                    await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
                return

        await event.respond("Comando inválido. Use /redirection para ver as opções disponíveis.")

    @client.on(events.NewMessage(pattern='/filters'))
    async def filters_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond(
                "**Uso do comando filters:**\n\n"
                "/filters <nome_redirecionamento> - Configurar filtros para um redirecionamento"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
            return
        filters = redirection.get("filters", {})
        filter_status = lambda f: "✅ Ignorar" if filters.get(f, False) else "❌ Permitir"
        response = f"**Filtros para '{redirection_id}':**\n\n"
        response += f"Texto: {filter_status('text')}\n"
        response += f"Fotos: {filter_status('photo')}\n"
        response += f"Vídeos: {filter_status('video')}\n"
        response += f"Áudio: {filter_status('audio')}\n"
        response += f"Documentos: {filter_status('document')}\n"
        response += f"Stickers: {filter_status('sticker')}\n"
        response += f"Animações: {filter_status('animation')}\n"
        response += f"Mensagens de voz: {filter_status('voice')}\n"
        response += f"Encaminhamentos: {filter_status('forward')}\n"
        response += f"Respostas: {filter_status('reply')}\n\n"
        response += "Para alterar, envie o tipo e o novo status (on/off):\n"
        response += "Exemplo: `text on` para ignorar mensagens de texto\n\n"
        response += "Envie /done quando terminar."
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "configuring_filters",
            "redirection_id": redirection_id,
            "phone": phone,
            "filters": filters.copy()
        }

    @client.on(events.NewMessage(pattern='/whitelist'))
    async def whitelist_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond(
                "**Uso do comando whitelist:**\n\n"
                "/whitelist <nome_redirecionamento> - Configurar lista de palavras permitidas"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
            return
        whitelist = redirection.get("whitelist", [])
        response = f"**Whitelist para '{redirection_id}':**\n\n"
        if whitelist:
            for word in whitelist:
                response += f"- {word}\n"
        else:
            response += "Nenhuma palavra na whitelist.\n"
        response += "\nEnvie as palavras que deseja adicionar à whitelist, uma por linha.\n"
        response += "Apenas mensagens com essas palavras serão processadas.\n"
        response += "Envie /clear para limpar a whitelist atual.\n"
        response += "Envie /done quando terminar."
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "configuring_whitelist",
            "redirection_id": redirection_id,
            "phone": phone,
            "whitelist": whitelist.copy()
        }

    @client.on(events.NewMessage(pattern='/blacklist'))
    async def blacklist_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond(
                "**Uso do comando blacklist:**\n\n"
                "/blacklist <nome_redirecionamento> - Configurar lista de palavras bloqueadas"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
            return
        blacklist = redirection.get("blacklist", [])
        response = f"**Blacklist para '{redirection_id}':**\n\n"
        if blacklist:
            for word in blacklist:
                response += f"- {word}\n"
        else:
            response += "Nenhuma palavra na blacklist.\n"
        response += "\nEnvie as palavras que deseja adicionar à blacklist, uma por linha.\n"
        response += "Mensagens com essas palavras serão ignoradas.\n"
        response += "Envie /clear para limpar a blacklist atual.\n"
        response += "Envie /done quando terminar."
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "configuring_blacklist",
            "redirection_id": redirection_id,
            "phone": phone,
            "blacklist": blacklist.copy()
        }

    @client.on(events.NewMessage(pattern='/watermark'))
    async def watermark_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond(
                "**Uso do comando watermark:**\n\n"
                "/watermark <nome_redirecionamento> - Configurar marca d'água para imagens"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
            return
        transformations = redirection.get("transformations", {})
        watermark = transformations.get("watermark", "")
        response = f"**Marca d'água para '{redirection_id}':**\n\n"
        if watermark:
            response += f"Atual: {watermark}\n\n"
        else:
            response += "Nenhuma marca d'água configurada.\n\n"
        response += "Envie o texto que deseja usar como marca d'água nas imagens.\n"
        response += "Envie /clear para remover a marca d'água atual.\n"
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "configuring_watermark",
            "redirection_id": redirection_id,
            "phone": phone
        }

    @client.on(events.NewMessage(pattern='/transform'))
    async def transform_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond(
                "**Uso do comando transform:**\n\n"
                "/transform <nome_redirecionamento> - Configurar transformações de texto"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await event.respond(f"Redirecionamento '{redirection_id}' não encontrado.")
            return
        transformations = redirection.get("transformations", {})
        text_transforms = transformations.get("text", {})
        response = f"**Transformações para '{redirection_id}':**\n\n"
        replacements = text_transforms.get("replacements", [])
        if replacements:
            response += "**Substituições simples:**\n"
            for old, new in replacements:
                response += f"- '{old}' → '{new}'\n"
        if "format" in text_transforms:
            response += f"\n**Formato personalizado:**\n{text_transforms['format']}\n"
        response += "\nOpções disponíveis:\n"
        response += "1. Adicionar substituição: envie no formato \"velho texto\" → \"novo texto\"\n"
        response += "2. Configurar formato: envie \"formato\" seguido do modelo (use [[Message.Text]] como placeholder)\n"
        response += "3. Envie /clear para remover todas as transformações\n"
        response += "4. Envie /done quando terminar\n"
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "configuring_transforms",
            "redirection_id": redirection_id,
            "phone": phone,
            "transformations": text_transforms.copy() if "text" in transformations else {}
        }

    @client.on(events.NewMessage(pattern='/chats'))
    async def chats_command(event):
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        client = teleshare.clients[phone]
        await client.get_dialogs(limit=None)
        dialogs = await client.get_dialogs()
        users = []
        groups = []
        channels = []
        bots = []
        for dialog in dialogs:
            entity = dialog.entity
            chat_id = str(entity.id)
            if (hasattr(entity, 'megagroup') and entity.megagroup) or (hasattr(entity, 'broadcast') and entity.broadcast):
                if not chat_id.startswith('-100'):
                    chat_id = f"-100{chat_id}"
            if hasattr(entity, 'bot') and entity.bot:
                bots.append((chat_id, entity.username or entity.first_name))
            elif hasattr(entity, 'megagroup') and entity.megagroup:
                groups.append((chat_id, entity.title))
            elif hasattr(entity, 'broadcast') and entity.broadcast:
                channels.append((chat_id, entity.title))
            elif hasattr(entity, 'username') or hasattr(entity, 'first_name'):
                name = entity.first_name
                if hasattr(entity, 'last_name') and entity.last_name:
                    name += f" {entity.last_name}"
                users.append((chat_id, name))
        response = f"**Chats disponíveis para {phone}:**\n\n"
        if users:
            response += "**Usuários:**\n"
            for id, name in users:
                response += f"ID: `{id}` - {name}\n"
            response += "\n"
        if groups:
            response += "**Grupos:**\n"
            for id, title in groups:
                response += f"ID: `{id}` - {title}\n"
            response += "\n"
        if channels:
            response += "**Canais:**\n"
            for id, title in channels:
                response += f"ID: `{id}` - {title}\n"
            response += "\n"
        if bots:
            response += "**Bots:**\n"
            for id, name in bots:
                response += f"ID: `{id}` - {name}\n"
        if len(response) > 4096:
            parts = [response[i:i+4096] for i in range(0, len(response), 4096)]
            for part in parts:
                await event.respond(part)
        else:
            await event.respond(response)

    @client.on(events.NewMessage(pattern='/config'))
    async def config_command(event):
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirections = storage.get_redirections(phone)
        if not redirections:
            await event.respond("Você não tem redirecionamentos configurados.")
            return
        response = f"**Configurações para {phone}:**\n\n"
        for redir_id, config in redirections.items():
            status = "✅ Ativo" if config.get("active", True) else "❌ Inativo"
            sources = ", ".join(config["sources"])
            destinations = ", ".join(config["destinations"])
            response += f"**{redir_id}** - {status}\nFontes: {sources}\nDestinos: {destinations}\n"
            filters = config.get("filters", {})
            active_filters = [k for k, v in filters.items() if v]
            if active_filters:
                response += f"Filtros: {', '.join(active_filters)}\n"
            whitelist = config.get("whitelist", [])
            if whitelist:
                response += f"Whitelist: {len(whitelist)} palavras\n"
            blacklist = config.get("blacklist", [])
            if blacklist:
                response += f"Blacklist: {len(blacklist)} palavras\n"
            transformations = config.get("transformations", {})
            if transformations:
                response += "Transformações: "
                if "text" in transformations:
                    response += "texto "
                if "watermark" in transformations:
                    response += "marca d'água "
                response += "\n"
            response += "\n"
        if len(response) > 4096:
            parts = [response[i:i+4096] for i in range(0, len(response), 4096)]
            for part in parts:
                await event.respond(part)
        else:
            await event.respond(response)

    @client.on(events.NewMessage(pattern='/backup'))
    async def backup_command(event):
        if await teleshare.backup_all_data():
            await event.respond("Backup manual realizado com sucesso!")
        else:
            await event.respond("Erro ao realizar backup manual. Verifique os logs.")

    @client.on(events.NewMessage(pattern='/schedule'))
    async def schedule_command(event):
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        redirections = storage.get_redirections(phone)
        if not redirections:
            await event.respond("Você não tem redirecionamentos configurados. Use /redirection para criar um.")
            return
        response = "Para agendar uma mensagem, envie os nomes dos sistemas de redirecionamento separados por vírgulas.\n"
        response += "Exemplo: sistema1,sistema2\n"
        response += f"Sistemas disponíveis: {', '.join(redirections.keys())}\n"
        response += "Envie /done para cancelar."
        await event.respond(response)
        user_id = event.sender_id
        user_states[user_id] = {
            "state": "waiting_schedule_redirections",
            "phone": phone,
            "teleshare": teleshare
        }

    # --- NOVO COMANDO: EDITAR AGENDAMENTO ---
    @client.on(events.NewMessage(pattern='/schedule_edit'))
    async def schedule_edit_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond("**Uso do comando:**\n`/schedule_edit <ID>` - Editar conteúdo da mensagem agendada")
            return
        
        try:
            edit_id = int(msg[1])
            phone = None
            for p in teleshare.clients.keys():
                me = await teleshare.clients[p].get_me()
                if me.id == event.sender_id:
                    phone = p
                    break
            
            if not phone:
                await event.respond("Conecte uma conta primeiro.")
                return

            # Verifica se o ID pertence ao usuário
            scheduled = teleshare.session_storage.get_scheduled_messages(phone)
            target = next((s for s in scheduled if s["id"] == edit_id), None)
            
            if not target:
                await event.respond(f"Agendamento ID {edit_id} não encontrado ou não pertence a você.")
                return

            await event.respond(
                f"📝 Editando Agendamento **ID {edit_id}**\n\n"
                f"Texto atual: `{target['message_data'].get('text', '')}`\n\n"
                "Envie a **NOVA** mensagem (texto, foto, vídeo) que substituirá a anterior.\n"
                "Se quiser manter o texto, copie e cole na legenda da nova mídia.\n"
                "Envie /done quando terminar."
            )
            
            user_states[event.sender_id] = {
                "state": "waiting_schedule_edit_media",
                "phone": phone,
                "teleshare": teleshare,
                "edit_id": edit_id,
                "message_data": {"text": "", "media": [], "buttons": [], "entities": []}
            }

        except ValueError:
            await event.respond("ID inválido. Use um número.")
        except Exception as e:
            logger.error(f"Erro em schedule_edit: {e}")
            await event.respond(f"Erro: {e}")

    @client.on(events.NewMessage(pattern='/schedule_list'))
    async def schedule_list_command(event):
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == event.sender_id:
                phone = p
                break
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        scheduled = teleshare.session_storage.get_scheduled_messages(phone)
        if not scheduled:
            await event.respond("Nenhuma mensagem agendada encontrada.")
            return
        response = f"**Mensagens agendadas para {phone}:**\n\n"
        for msg in scheduled:
            response += f"**ID: {msg['id']}**\n"
            response += f"Sistemas: {', '.join(msg['redirection_ids'])}\n"
            response += f"Tipo: {msg['schedule_type']}\n"
            if msg["schedule_type"] == "once":
                response += f"Data/Hora: {msg['schedule_time'].strftime('%d/%m/%Y %H:%M')}\n"
            else:
                response += f"Hora diária: {msg['daily_time'].strftime('%H:%M')}\n"
            response += f"Texto: {msg['message_data']['text'][:50]}{'...' if len(msg['message_data']['text']) > 50 else ''}\n"
            response += f"Mídias: {len(msg['message_data']['media'])}\n"
            response += f"Botões: {len(msg['message_data']['buttons'])}\n"
            response += "\n"
        if len(response) > 4096:
            parts = [response[i:i+4096] for i in range(0, len(response), 4096)]
            for part in parts:
                await event.respond(part)
        else:
            await event.respond(response)

    @client.on(events.NewMessage(pattern='/schedule_remove'))
    async def schedule_remove_command(event):
        msg = event.message.text.split()
        if len(msg) < 2:
            await event.respond("**Uso do comando schedule_remove:**\n\n/schedule_remove <ID> - Remover mensagem agendada")
            return
        try:
            scheduled_id = int(msg[1])
            if teleshare.session_storage.delete_scheduled_message(scheduled_id):
                await event.respond(f"Mensagem agendada ID {scheduled_id} removida com sucesso.")
            else:
                await event.respond(f"Erro ao remover mensagem agendada ID {scheduled_id}.")
        except Exception as e:
            await event.respond(f"Erro ao processar comando: {str(e)}")