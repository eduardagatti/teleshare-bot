# handlers/commands.py
import logging
import os
from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError, PhoneCodeExpiredError, PhoneCodeInvalidError
from telethon.tl import types
from utils.filters import validate_phone_number
from handlers.messages import setup_message_handlers

logger = logging.getLogger(__name__)

# Armazena temporariamente o estado dos usuários durante interações de configuração
user_states = {}

async def setup_command_handlers(client, storage, teleshare):
    """Configura manipuladores de comandos"""
    
    # Handler para processar mensagens baseadas no estado do usuário
    @client.on(events.NewMessage(pattern=lambda e: True))
    async def process_state_messages(event):
        """Processa mensagens com base no estado do usuário"""
        # Ignora comandos específicos (serão tratados por outros handlers)
        if event.raw_text and event.raw_text.startswith('/') and any(event.raw_text.startswith(f"/{cmd}") for cmd in 
                                                                   ["start", "help", "connect", "redirection", 
                                                                    "filters", "transform", "whitelist", "blacklist", 
                                                                    "watermark", "config", "chats", "code"]):
            return
        
        # Processa apenas mensagens privadas
        if not event.is_private:
            return
            
        user_id = event.sender_id
        
        if user_id not in user_states:
            return
        
        state = user_states[user_id]
        text = event.raw_text
        
        if state["state"] == "waiting_phone":
            phone = validate_phone_number(text)
            if phone:
                try:
                    result = await state["teleshare"].start_client(phone)
                    if result is True:
                        await event.respond(f"Conexão bem-sucedida para {phone} usando sessão salva!")
                        del user_states[user_id]
                    elif result:  # Retornou um client pendente
                        await event.respond(
                            f"Um código de login foi enviado para {phone}. "
                            "Envie o código aqui em até 2 minutos, ou ele expirará. "
                            "Adicione o prefixo 'aa' antes do código (ex.: aa12345) para evitar bloqueios do Telegram.\n\n"
                            "Exemplo: Se o código for 12345, envie 'aa12345' ou use /code {phone} aa12345.\n\n"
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
                    if state["client"].is_connected():
                        await state["client"].disconnect()
                    del user_states[user_id]
                    return
                
                code = text.strip()
                if code.lower().startswith("aa"):
                    code = code[2:]
                
                try:
                    await state["client"].sign_in(state["phone"], code)
                    await setup_message_handlers(state["client"], storage)
                    state["teleshare"].clients[state["phone"]] = state["client"]
                    await event.respond(f"Conexão bem-sucedida para {state['phone']}!")
                    logger.info(f"Cliente autenticado para {state['phone']}")
                    del user_states[user_id]
                except SessionPasswordNeededError:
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
            except PhoneCodeExpiredError:
                await event.respond(
                    "O código expirou. Use /connect novamente para receber um novo código."
                )
                if state["client"].is_connected():
                    await state["client"].disconnect()
                del user_states[user_id]
            except PhoneCodeInvalidError:
                state["attempts"] = state.get("attempts", 0) + 1
                await event.respond(
                    "O código digitado é inválido. "
                    "Verifique se copiou o código correto, adicione o prefixo 'aa' (ex.: aa12345) e tente novamente. "
                    "Use /connect para receber um novo código, se necessário."
                )
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                await event.respond(
                    f"Erro ao validar autenticação: {str(e)}. "
                    "Tente novamente com /connect para receber um novo código."
                )
                if state["client"].is_connected():
                    await state["client"].disconnect()
                logger.error(f"Erro ao autenticar {state['phone']}: {e}")
                del user_states[user_id]
            return
        
        if state["state"] == "waiting_2fa":
            try:
                if state.get("attempts", 0) >= 3:
                    await event.respond(
                        "Número máximo de tentativas para a senha de 2FA atingido. "
                        "Use /connect novamente para reiniciar o processo."
                    )
                    if state["client"].is_connected():
                        await state["client"].disconnect()
                    del user_states[user_id]
                    return
                
                password = text.strip()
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
                if state["client"].is_connected():
                    await state["client"].disconnect()
                del user_states[user_id]
            return
        
        if state["state"] == "waiting_sources_destinations":
            logger.info(f"Processando fontes e destinos: '{text}'")
            if text.startswith('/'):
                await event.respond("Operação cancelada.")
                del user_states[user_id]
                return
            try:
                parts = text.split('-')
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
                
                if storage.add_redirection(state["phone"], state["redirection_id"], corrected_sources, corrected_destinations):
                    await event.respond(
                        f"Redirecionamento '{state['redirection_id']}' adicionado com sucesso.\n\n"
                        f"Fontes: {', '.join(corrected_sources)}\n"
                        f"Destinos: {', '.join(corrected_destinations)}"
                    )
                    # Reconfigurar os handlers de mensagens após adicionar o redirecionamento
                    client = teleshare.clients.get(state["phone"])
                    if client:
                        logger.info(f"Reconfigurando handlers de mensagens para {state['phone']} após adicionar redirecionamento '{state['redirection_id']}'")
                        await setup_message_handlers(client, storage)
                    else:
                        logger.error(f"Cliente {state['phone']} não encontrado para reconfiguração")
                else:
                    await event.respond(f"Erro ao adicionar redirecionamento '{state['redirection_id']}'")
                
                del user_states[user_id]
            except Exception as e:
                await event.respond(
                    f"Erro ao processar entrada: {str(e)}\n\n"
                    "Formato esperado: FONTE1,FONTE2 - DESTINO1,DESTINO2\n"
                    "Exemplo: 123456789 - 987654321"
                )
            return
        
        if state["state"] == "configuring_filters":
            if text.lower() == '/done':
                if storage.update_redirection_filters(state["phone"], state["redirection_id"], state["filters"]):
                    await event.respond(f"Filtros para '{state['redirection_id']}' atualizados com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar filtros para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            try:
                parts = text.lower().split()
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
            if text.lower() == '/done':
                if storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"]):
                    await event.respond(f"Whitelist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar whitelist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if text.lower() == '/clear':
                state["whitelist"] = []
                await event.respond("Whitelist limpa. Envie /done para salvar ou adione novas palavras.")
                return
            words = [line.strip() for line in text.split('\n') if line.strip()]
            state["whitelist"].extend(words)
            await event.respond(f"{len(words)} palavra(s) adicionada(s) à whitelist. Total: {len(state['whitelist'])}.\nEnvie /done para salvar.")
            return
        
        if state["state"] == "configuring_blacklist":
            if text.lower() == '/done':
                if storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"]):
                    await event.respond(f"Blacklist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await event.respond(f"Erro ao atualizar blacklist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if text.lower() == '/clear':
                state["blacklist"] = []
                await event.respond("Blacklist limpa. Envie /done para salvar ou adicione novas palavras.")
                return
            words = [line.strip() for line in text.split('\n') if line.strip()]
            state["blacklist"].extend(words)
            await event.respond(f"{len(words)} palavra(s) adicionada(s) à blacklist. Total: {len(state['blacklist'])}.\nEnvie /done para salvar.")
            return
        
        if state["state"] == "configuring_watermark":
            if text.lower() == '/done':
                del user_states[user_id]
                return
            if text.lower() == '/clear':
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
                transformations["watermark"] = text
                if storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations):
                    await event.respond(f"Marca d'água para '{state['redirection_id']}' definida como: {text}")
                else:
                    await event.respond(f"Erro ao definir marca d'água para '{state['redirection_id']}'")
            del user_states[user_id]
            return
        
        if state["state"] == "configuring_transforms":
            if text.lower() == '/done':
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
            if text.lower() == '/clear':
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
                if "→" in text or "->" in text:
                    text = text.replace("->", "→")
                    parts = text.split("→")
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
                elif text.lower().startswith("formato"):
                    format_text = text[7:].strip()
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
    
    # Comando /start
    @client.on(events.NewMessage(pattern="/start"))
    async def start_command(event):
        """Comando de início"""
        if not event.is_private:
            return
        await event.respond(
            "Bem-vindo ao TeleShare! 📱\n\n"
            "Este bot permite configurar redirecionamentos automáticos de mensagens entre chats.\n\n"
            "Use /help para ver a lista de comandos disponíveis."
        )
    
    # Comando /help
    @client.on(events.NewMessage(pattern="/help"))
    async def help_command(event):
        """Comando de ajuda"""
        if not event.is_private:
            return
        help_text = (
            "**Comandos disponíveis no TeleShare:**\n\n"
            "/connect - Conectar uma conta do Telegram\n"
            "/redirection - Gerenciar redirecionamentos\n"
            "/filters - Configurar filtros de mensagem\n"
            "/transform - Configurar transformações de mensagem\n"
            "/whitelist - Configurar lista de palavras permitidas\n"
            "/blacklist - Configurar lista de palavras bloqueadas\n"
            "/watermark - Configurar marca d'água para imagens\n"
            "/config - Ver configurações atuais\n"
            "/chats - Listar chats disponíveis\n"
            "/code - Enviar código de autenticação"
        )
        await event.respond(help_text)
    
    # Comando /connect
    @client.on(events.NewMessage(pattern="/connect"))
    async def connect_command(event):
        """Comando para conectar conta do Telegram"""
        if not event.is_private:
            return
        user_id = event.sender_id
        teleshare = client.teleshare  # Assuming teleshare is attached to client
        
        if user_id in user_states:
            if "client" in user_states[user_id]:
                try:
                    if user_states[user_id]["client"].is_connected():
                        await user_states[user_id]["client"].disconnect()
                except Exception as e:
                    logger.error(f"Erro ao desconectar cliente pendente: {e}")
            del user_states[user_id]
        
        args = event.raw_text.split()
        if len(args) < 2:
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
            return
        
        phone = args[1].replace("+", "").strip()
        if not phone.isdigit():
            await event.respond("O número de telefone deve conter apenas dígitos.")
            return
        
        result = await teleshare.start_client(phone)
        
        if result is True:
            await event.respond(f"Conta {phone} conectada com sucesso!")
            if user_id in user_states:
                del user_states[user_id]
        elif result is None:
            await event.respond(f"Erro ao conectar {phone}. Verifique o número e tente novamente.")
            if user_id in user_states:
                del user_states[user_id]
        else:
            await event.respond(
                f"Um código foi enviado para {phone}. Digite o código recebido usando:\n"
                f"/code {phone} aa<código>\n\n"
                "Exemplo: /code 5511987654321 aa12345\n"
                "Dica: Use o prefixo 'aa' antes do código para evitar bloqueios."
            )
            user_states[user_id] = {
                "state": "waiting_auth",
                "phone": phone,
                "client": result,
                "teleshare": teleshare,
                "attempts": 0
            }
    
    # Comando /redirection
    @client.on(events.NewMessage(pattern="/redirection"))
    async def redirection_command(event):
        """Comando para gerenciar redirecionamentos"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
        if len(msg) == 1:
            await event.respond(
                "**Uso do comando redirection:**\n\n"
                "/redirection add <nome> - Adicionar novo redirecionamento\n"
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
                if not redirections or not phone:
                    await event.respond("Você não tem redirecionamentos configurados ou não está conectado.")
                    return
                response = "**Seus redirecionamentos:**\n\n"
                for redir_id, config in redirections.items():
                    status = "✅ Ativo" if config.get("active", True) else "❌ Inativo"
                    sources = ", ".join(config["sources"])
                    destinations = ", ".join(config["destinations"])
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
                    await event.respond(f"Já existe um redirecionamento com o nome '{redirection_id}'.")
                    return
                await event.respond(
                    f"Redirecionamento '{redirection_id}':\n\n"
                    "Envie as IDs de fonte e destino no formato:\n"
                    "FONTE1,FONTE2 - DESTINO1,DESTINO2\n\n"
                    "Use /chats para listar as IDs disponíveis."
                )
                user_states[event.sender_id] = {
                    "state": "waiting_sources_destinations",
                    "redirection_id": redirection_id,
                    "phone": phone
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
    
    # Comando /filters
    @client.on(events.NewMessage(pattern="/filters"))
    async def filters_command(event):
        """Comando para configurar filtros"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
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
        user_states[event.sender_id] = {
            "state": "configuring_filters",
            "redirection_id": redirection_id,
            "phone": phone,
            "filters": filters.copy()
        }
    
    # Comando /whitelist
    @client.on(events.NewMessage(pattern="/whitelist"))
    async def whitelist_command(event):
        """Comando para configurar whitelist"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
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
        user_states[event.sender_id] = {
            "state": "configuring_whitelist",
            "redirection_id": redirection_id,
            "phone": phone,
            "whitelist": whitelist.copy()
        }
    
    # Comando /blacklist
    @client.on(events.NewMessage(pattern="/blacklist"))
    async def blacklist_command(event):
        """Comando para configurar blacklist"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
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
        user_states[event.sender_id] = {
            "state": "configuring_blacklist",
            "redirection_id": redirection_id,
            "phone": phone,
            "blacklist": blacklist.copy()
        }
    
    # Comando /watermark
    @client.on(events.NewMessage(pattern="/watermark"))
    async def watermark_command(event):
        """Comando para configurar marca d'água"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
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
        response += "Envie /done para concluir."
        await event.respond(response)
        user_states[event.sender_id] = {
            "state": "configuring_watermark",
            "redirection_id": redirection_id,
            "phone": phone
        }
    
    # Comando /transform
    @client.on(events.NewMessage(pattern="/transform"))
    async def transform_command(event):
        """Comando para configurar transformações de texto"""
        if not event.is_private:
            return
        msg = event.raw_text.split()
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
        user_states[event.sender_id] = {
            "state": "configuring_transforms",
            "redirection_id": redirection_id,
            "phone": phone,
            "transformations": text_transforms.copy() if "text" in transformations else {}
        }
    
    # Comando /chats
    @client.on(events.NewMessage(pattern="/chats"))
    async def chats_command(event):
        """Comando para listar chats disponíveis"""
        if not event.is_private:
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
        
        user_client = teleshare.clients[phone]
        dialogs = await user_client.get_dialogs()
        users = []
        groups = []
        channels = []
        bots = []
        
        for dialog in dialogs:
            chat = dialog.entity
            chat_id = str(chat.id)
            if isinstance(chat, (types.Chat, types.Channel)):
                if not chat_id.startswith('-100') and isinstance(chat, types.Channel):
                    chat_id = f"-100{chat_id}"
            
            if isinstance(chat, types.User):
                if chat.bot:
                    bots.append((chat_id, chat.username or chat.first_name))
                else:
                    name = chat.first_name
                    if chat.last_name:
                        name += f" {chat.last_name}"
                    users.append((chat_id, name))
            elif isinstance(chat, types.Chat):
                groups.append((chat_id, chat.title))
            elif isinstance(chat, types.Channel):
                channels.append((chat_id, chat.title))
        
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
    
    # Comando /config
    @client.on(events.NewMessage(pattern="/config"))
    async def config_command(event):
        """Comando para ver configurações atuais"""
        if not event.is_private:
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
    
    # Comando /code
    @client.on(events.NewMessage(pattern="/code"))
    async def code_command(event):
        """Comando para enviar o código de autenticação"""
        if not event.is_private:
            return
        user_id = event.sender_id
        if user_id not in user_states or user_states[user_id]["state"] != "waiting_auth":
            await event.respond("Nenhum processo de conexão pendente. Use /connect primeiro.")
            return
        
        args = event.raw_text.split()
        if len(args) < 3:
            await event.respond("Uso: /code <telefone> aa<código>")
            return
        
        phone = args[1]
        code = args[2].replace("aa", "").strip()
        
        state = user_states[user_id]
        if state["phone"] != phone:
            await event.respond("Número de telefone inválido para este processo de conexão.")
            return
        
        try:
            try:
                await state["client"].sign_in(state["phone"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[phone] = state["client"]
                await event.respond(f"Conta {phone} conectada com sucesso!")
                logger.info(f"Cliente autenticado para {phone} via /code")
                del user_states[user_id]
            except SessionPasswordNeededError:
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
        except Exception as e:
            await event.respond(f"Erro ao conectar {phone}: {e}")
            if state["client"].is_connected():
                await state["client"].disconnect()
            state["teleshare"].clients.pop(phone, None)
            del user_states[user_id]
    
    logger.info("Handlers de comandos configurados com sucesso")
