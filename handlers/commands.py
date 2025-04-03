# handlers/commands.py
import logging
import os
from pyrogram import Client, filters
from pyrogram.types import Message
from utils.filters import validate_phone_number
from handlers.messages import setup_message_handlers

logger = logging.getLogger(__name__)

# Armazena temporariamente o estado dos usuários durante interações de configuração
user_states = {}

async def setup_command_handlers(client: Client, storage, teleshare):
    """Configura manipuladores de comandos"""
    
    # Manipulador genérico para processar estados
    @client.on_message(filters.private & ~filters.command(["start", "help", "connect", "redirection", "filters", "transform", "whitelist", "blacklist", "watermark", "config", "chats", "test_premium", "code"]))
    async def process_state_messages(client, message):
        """Processa mensagens com base no estado do usuário"""
        user_id = message.from_user.id
        
        if user_id not in user_states:
            return
        
        state = user_states[user_id]
        text = message.text
        
        if state["state"] == "waiting_phone":
            phone = validate_phone_number(text)
            if phone:
                try:
                    result = await state["teleshare"].start_client(phone)
                    if result is True:
                        await message.reply(f"Conexão bem-sucedida para {phone} usando sessão salva!")
                        del user_states[user_id]
                    elif result:  # Retornou um client pendente
                        sent_code = await result.send_code(phone)  # Enviar código e capturar phone_code_hash
                        await message.reply(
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
                            "phone_code_hash": sent_code.phone_code_hash,  # Armazenar phone_code_hash
                            "attempts": 0
                        }
                    else:
                        await message.reply(f"Erro ao conectar {phone}. Tente novamente com /connect.")
                except Exception as e:
                    if "AuthRestartError" in str(e):
                        await message.reply(
                            "O Telegram está enfrentando problemas internos. "
                            "Tente novamente com /connect para reiniciar o processo."
                        )
                    else:
                        await message.reply(f"Erro ao conectar {phone}: {str(e)}\nTente novamente com /connect.")
                    logger.error(f"Erro ao conectar {phone}: {e}")
            else:
                await message.reply(
                    "Número de telefone inválido. Tente novamente no formato internacional:\n"
                    "Exemplos: 5511987654321, 14155552671"
                )
            return
        
        if state["state"] == "waiting_auth":
            try:
                if state.get("attempts", 0) >= 3:
                    await message.reply(
                        "Número máximo de tentativas atingido. "
                        "Use /connect novamente para reiniciar o processo e receber um novo código."
                    )
                    if state["client"].is_connected:
                        await state["client"].stop()
                    del user_states[user_id]
                    return
                
                code = text.strip()
                if code.lower().startswith("aa"):
                    code = code[2:]
                
                await state["client"].sign_in(state["phone"], state["phone_code_hash"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await message.reply(f"Conexão bem-sucedida para {state['phone']}!")
                logger.info(f"Cliente autenticado para {state['phone']}")
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if "confirmation code has expired" in str(e).lower():
                    await message.reply(
                        "O código expirou. "
                        "Use /connect novamente para receber um novo código."
                    )
                    if state["client"].is_connected:
                        await state["client"].stop()
                    del user_states[user_id]
                elif "phone code entered was invalid" in str(e).lower():
                    await message.reply(
                        "O código digitado é inválido. "
                        "Verifique se copiou o código correto, adicione o prefixo 'aa' (ex.: aa12345) e tente novamente. "
                        "Use /connect para receber um novo código, se necessário."
                    )
                elif "Two-steps verification is enabled" in str(e).lower():
                    await message.reply(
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
                    return  # Não encerrar o cliente, apenas mudar o estado
                else:
                    await message.reply(
                        f"Erro ao validar autenticação: {str(e)}. "
                        "Tente novamente com /connect para receber um novo código."
                    )
                    if state["client"].is_connected:
                        await state["client"].stop()
                    logger.error(f"Erro ao autenticar {state['phone']}: {e}")
                    del user_states[user_id]
            return
        
        if state["state"] == "waiting_2fa":
            try:
                if state.get("attempts", 0) >= 3:
                    await message.reply(
                        "Número máximo de tentativas para a senha de 2FA atingido. "
                        "Use /connect novamente para reiniciar o processo."
                    )
                    if state["client"].is_connected:
                        await state["client"].stop()
                    del user_states[user_id]
                    return
                
                password = text.strip()
                if password.lower().startswith("aa"):
                    password = password[2:]
                
                await state["client"].sign_in(password=password)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[state["phone"]] = state["client"]
                await message.reply(f"Conexão bem-sucedida para {state['phone']} com 2FA!")
                logger.info(f"Cliente autenticado com 2FA para {state['phone']}")
                del user_states[user_id]
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                await message.reply(
                    f"Erro ao validar senha de 2FA: {str(e)}. "
                    "Verifique sua senha de 2FA, adicione o prefixo 'aa' (ex.: aa1234) se necessário, ou tente novamente com /connect."
                )
                logger.error(f"Erro ao autenticar 2FA para {state['phone']}: {e}")
                if state["client"].is_connected:
                    await state["client"].stop()
                del user_states[user_id]
            return
        
        if state["state"] == "waiting_sources_destinations":
            logger.info(f"Processando fontes e destinos: '{text}'")
            if text.startswith('/'):
                await message.reply("Operação cancelada.")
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
                    await message.reply(
                        f"Redirecionamento '{state['redirection_id']}' adicionado com sucesso.\n\n"
                        f"Fontes: {', '.join(corrected_sources)}\n"
                        f"Destinos: {', '.join(corrected_destinations)}"
                    )
                else:
                    await message.reply(f"Erro ao adicionar redirecionamento '{state['redirection_id']}'")
                
                del user_states[user_id]
            except Exception as e:
                await message.reply(
                    f"Erro ao processar entrada: {str(e)}\n\n"
                    "Formato esperado: FONTE1,FONTE2 - DESTINO1,DESTINO2\n"
                    "Exemplo: 123456789 - 987654321"
                )
            return
        
        if state["state"] == "configuring_filters":
            if text.lower() == '/done':
                if storage.update_redirection_filters(state["phone"], state["redirection_id"], state["filters"]):
                    await message.reply(f"Filtros para '{state['redirection_id']}' atualizados com sucesso.")
                else:
                    await message.reply(f"Erro ao atualizar filtros para '{state['redirection_id']}'")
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
                await message.reply(f"Mensagens do tipo '{filter_type}' serão {status_text}.")
            except Exception as e:
                await message.reply(
                    f"Erro ao processar entrada: {str(e)}\n\n"
                    "Formato esperado: tipo on/off\n"
                    "Exemplo: text on"
                )
            return
        
        if state["state"] == "configuring_whitelist":
            if text.lower() == '/done':
                if storage.add_whitelist(state["phone"], state["redirection_id"], state["whitelist"]):
                    await message.reply(f"Whitelist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await message.reply(f"Erro ao atualizar whitelist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if text.lower() == '/clear':
                state["whitelist"] = []
                await message.reply("Whitelist limpa. Envie /done para salvar ou adicione novas palavras.")
                return
            words = [line.strip() for line in text.split('\n') if line.strip()]
            state["whitelist"].extend(words)
            await message.reply(f"{len(words)} palavra(s) adicionada(s) à whitelist. Total: {len(state['whitelist'])}.\nEnvie /done para salvar.")
            return
        
        if state["state"] == "configuring_blacklist":
            if text.lower() == '/done':
                if storage.add_blacklist(state["phone"], state["redirection_id"], state["blacklist"]):
                    await message.reply(f"Blacklist para '{state['redirection_id']}' atualizada com sucesso.")
                else:
                    await message.reply(f"Erro ao atualizar blacklist para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if text.lower() == '/clear':
                state["blacklist"] = []
                await message.reply("Blacklist limpa. Envie /done para salvar ou adicione novas palavras.")
                return
            words = [line.strip() for line in text.split('\n') if line.strip()]
            state["blacklist"].extend(words)
            await message.reply(f"{len(words)} palavra(s) adicionada(s) à blacklist. Total: {len(state['blacklist'])}.\nEnvie /done para salvar.")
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
                await message.reply(f"Marca d'água removida de '{state['redirection_id']}'.")
                del user_states[user_id]
                return
            redirection = storage.get_redirection(state["phone"], state["redirection_id"])
            if redirection:
                transformations = redirection.get("transformations", {}).copy()
                transformations["watermark"] = text
                if storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations):
                    await message.reply(f"Marca d'água para '{state['redirection_id']}' definida como: {text}")
                else:
                    await message.reply(f"Erro ao definir marca d'água para '{state['redirection_id']}'")
            del user_states[user_id]
            return
        
        if state["state"] == "configuring_transforms":
            if text.lower() == '/done':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection:
                    transformations = redirection.get("transformations", {}).copy()
                    transformations["text"] = state["transformations"]
                    if storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations):
                        await message.reply(f"Transformações para '{state['redirection_id']}' atualizadas com sucesso.")
                    else:
                        await message.reply(f"Erro ao atualizar transformações para '{state['redirection_id']}'")
                del user_states[user_id]
                return
            if text.lower() == '/clear':
                redirection = storage.get_redirection(state["phone"], state["redirection_id"])
                if redirection and "transformations" in redirection:
                    transformations = redirection["transformations"].copy()
                    if "text" in transformations:
                        del transformations["text"]
                    storage.update_redirection_transformations(state["phone"], state["redirection_id"], transformations)
                await message.reply(f"Transformações de texto removidas de '{state['redirection_id']}'.")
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
                    await message.reply(f"Substituição adicionada: '{old_text}' → '{new_text}'")
                elif text.lower().startswith("formato"):
                    format_text = text[7:].strip()
                    if "[[Message.Text]]" not in format_text:
                        await message.reply("O formato deve conter '[[Message.Text]]' como placeholder.")
                        return
                    state["transformations"]["format"] = format_text
                    await message.reply(f"Formato definido para: {format_text}")
                else:
                    await message.reply(
                        "Formato não reconhecido. Use um dos seguintes formatos:\n\n"
                        "1. Para substituições: \"velho texto\" → \"novo texto\"\n"
                        "2. Para formato: formato [[Seu texto aqui]] [[Message.Text]] [[Mais texto]]\n"
                        "3. /clear para remover todas as transformações\n"
                        "4. /done para salvar"
                    )
            except Exception as e:
                await message.reply(f"Erro ao processar entrada: {str(e)}")
            return
    
    @client.on_message(filters.command("start") & filters.private)
    async def start_command(client, message):
        """Comando de início"""
        await message.reply(
            "Bem-vindo ao TeleShare! 📱\n\n"
            "Este bot permite configurar redirecionamentos automáticos de mensagens entre chats.\n\n"
            "Use /help para ver a lista de comandos disponíveis."
        )
    
    @client.on_message(filters.command("help") & filters.private)
    async def help_command(client, message):
        """Comando de ajuda"""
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
            "/test_premium - Testar envio de emoji premium\n"
            "/code - Enviar código de autenticação"
        )
        await message.reply(help_text)
    
    @client.on_message(filters.command("connect") & filters.private)
    async def connect_command(client: Client, message: Message):
        """Comando para conectar conta do Telegram"""
        user_id = message.from_user.id
        teleshare = client.teleshare  # Obter teleshare do client
    
        if user_id in user_states:
            if "client" in user_states[user_id]:
                try:
                    if user_states[user_id]["client"].is_connected:
                        await user_states[user_id]["client"].stop()
                except Exception as e:
                    logger.error(f"Erro ao desconectar cliente pendente: {e}")
            del user_states[user_id]
    
        if len(message.command) < 2:
            await message.reply(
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
    
        phone = message.command[1].replace("+", "").strip()
        if not phone.isdigit():
            await message.reply("O número de telefone deve conter apenas dígitos.")
            return
    
        result = await teleshare.start_client(phone)
    
        if result is True:
            await message.reply(f"Conta {phone} conectada com sucesso!")
            if user_id in user_states:
                del user_states[user_id]
        elif result is None:
            await message.reply(f"Erro ao conectar {phone}. Verifique o número e tente novamente.")
            if user_id in user_states:
                del user_states[user_id]
        else:
            # Cliente retornado para autenticação manual
            sent_code = await result.send_code(phone)  # Capturar phone_code_hash
            await message.reply(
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
                "phone_code_hash": sent_code.phone_code_hash  # Armazenar phone_code_hash
            }
    
    @client.on_message(filters.command("redirection") & filters.private)
    async def redirection_command(client, message):
        """Comando para gerenciar redirecionamentos"""
        msg = message.text.split()
        if len(msg) == 1:
            await message.reply(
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
                if me.id == message.from_user.id:
                    phone = p
                    break
            if action == "list":
                redirections = storage.get_redirections(phone)
                if not redirections or not phone:
                    await message.reply("Você não tem redirecionamentos configurados ou não está conectado.")
                    return
                response = "**Seus redirecionamentos:**\n\n"
                for redir_id, config in redirections.items():
                    status = "✅ Ativo" if config.get("active", True) else "❌ Inativo"
                    sources = ", ".join(config["sources"])
                    destinations = ", ".join(config["destinations"])
                    response += f"**{redir_id}** - {status}\nFontes: {sources}\nDestinos: {destinations}\n\n"
                await message.reply(response)
                return
            if action == "add" and len(msg) >= 3:
                if not phone:
                    await message.reply("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                redirections = storage.get_redirections(phone)
                if redirections and redirection_id in redirections:
                    await message.reply(f"Já existe um redirecionamento com o nome '{redirection_id}'.")
                    return
                await message.reply(
                    f"Redirecionamento '{redirection_id}':\n\n"
                    "Envie as IDs de fonte e destino no formato:\n"
                    "FONTE1,FONTE2 - DESTINO1,DESTINO2\n\n"
                    "Use /chats para listar as IDs disponíveis."
                )
                user_id = message.from_user.id
                user_states[user_id] = {
                    "state": "waiting_sources_destinations",
                    "redirection_id": redirection_id,
                    "phone": phone
                }
                return
            if action == "remove" and len(msg) >= 3:
                if not phone:
                    await message.reply("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                if storage.remove_redirection(phone, redirection_id):
                    await message.reply(f"Redirecionamento '{redirection_id}' removido com sucesso.")
                else:
                    await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
                return
            if action == "status" and len(msg) >= 4:
                if not phone:
                    await message.reply("Conecte uma conta primeiro com /connect.")
                    return
                redirection_id = msg[2]
                status = msg[3].lower() == "on"
                if storage.set_redirection_active(phone, redirection_id, status):
                    status_text = "ativado" if status else "desativado"
                    await message.reply(f"Redirecionamento '{redirection_id}' {status_text} com sucesso.")
                else:
                    await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
                return
        await message.reply("Comando inválido. Use /redirection para ver as opções disponíveis.")
    
    @client.on_message(filters.command("filters") & filters.private)
    async def filters_command(client, message):
        """Comando para configurar filtros"""
        msg = message.text.split()
        if len(msg) < 2:
            await message.reply(
                "**Uso do comando filters:**\n\n"
                "/filters <nome_redirecionamento> - Configurar filtros para um redirecionamento"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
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
        await message.reply(response)
        user_id = message.from_user.id
        user_states[user_id] = {
            "state": "configuring_filters",
            "redirection_id": redirection_id,
            "phone": phone,
            "filters": filters.copy()
        }
    
    @client.on_message(filters.command("whitelist") & filters.private)
    async def whitelist_command(client, message):
        """Comando para configurar whitelist"""
        msg = message.text.split()
        if len(msg) < 2:
            await message.reply(
                "**Uso do comando whitelist:**\n\n"
                "/whitelist <nome_redirecionamento> - Configurar lista de palavras permitidas"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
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
        await message.reply(response)
        user_id = message.from_user.id
        user_states[user_id] = {
            "state": "configuring_whitelist",
            "redirection_id": redirection_id,
            "phone": phone,
            "whitelist": whitelist.copy()
        }
    
    @client.on_message(filters.command("blacklist") & filters.private)
    async def blacklist_command(client, message):
        """Comando para configurar blacklist"""
        msg = message.text.split()
        if len(msg) < 2:
            await message.reply(
                "**Uso do comando blacklist:**\n\n"
                "/blacklist <nome_redirecionamento> - Configurar lista de palavras bloqueadas"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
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
        await message.reply(response)
        user_id = message.from_user.id
        user_states[user_id] = {
            "state": "configuring_blacklist",
            "redirection_id": redirection_id,
            "phone": phone,
            "blacklist": blacklist.copy()
        }
    
    @client.on_message(filters.command("watermark") & filters.private)
    async def watermark_command(client, message):
        """Comando para configurar marca d'água"""
        msg = message.text.split()
        if len(msg) < 2:
            await message.reply(
                "**Uso do comando watermark:**\n\n"
                "/watermark <nome_redirecionamento> - Configurar marca d'água para imagens"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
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
        await message.reply(response)
        user_id = message.from_user.id
        user_states[user_id] = {
            "state": "configuring_watermark",
            "redirection_id": redirection_id,
            "phone": phone
        }
    
    @client.on_message(filters.command("transform") & filters.private)
    async def transform_command(client, message):
        """Comando para configurar transformações de texto"""
        msg = message.text.split()
        if len(msg) < 2:
            await message.reply(
                "**Uso do comando transform:**\n\n"
                "/transform <nome_redirecionamento> - Configurar transformações de texto"
            )
            return
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirection_id = msg[1]
        redirection = storage.get_redirection(phone, redirection_id)
        if not redirection:
            await message.reply(f"Redirecionamento '{redirection_id}' não encontrado.")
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
        await message.reply(response)
        user_id = message.from_user.id
        user_states[user_id] = {
            "state": "configuring_transforms",
            "redirection_id": redirection_id,
            "phone": phone,
            "transformations": text_transforms.copy() if "text" in transformations else {}
        }
    
    @client.on_message(filters.command("chats") & filters.private)
    async def chats_command(client, message):
        """Comando para listar chats disponíveis"""
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
    
        user_client = teleshare.clients[phone]
        dialogs = await user_client.get_chats()
        users = []
        groups = []
        channels = []
        bots = []
    
        for dialog in dialogs:
            chat = dialog.chat
            chat_id = str(chat.id)
            if (hasattr(chat, 'is_group') and chat.is_group) or (hasattr(chat, 'is_channel') and chat.is_channel):
                if not chat_id.startswith('-100'):
                    chat_id = f"-100{chat_id}"
        
            if hasattr(chat, 'is_bot') and chat.is_bot:
                bots.append((chat_id, chat.username or chat.first_name))
            elif hasattr(chat, 'is_group') and chat.is_group:
                groups.append((chat_id, chat.title))
            elif hasattr(chat, 'is_channel') and chat.is_channel:
                channels.append((chat_id, chat.title))
            elif hasattr(chat, 'username') or hasattr(chat, 'first_name'):
                name = chat.first_name
                if hasattr(chat, 'last_name') and chat.last_name:
                    name += f" {chat.last_name}"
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
                await message.reply(part)
        else:
            await message.reply(response)
    
    @client.on_message(filters.command("config") & filters.private)
    async def config_command(client, message):
        """Comando para ver configurações atuais"""
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        redirections = storage.get_redirections(phone)
        if not redirections:
            await message.reply("Você não tem redirecionamentos configurados.")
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
                await message.reply(part)
        else:
            await message.reply(response)
    
    @client.on_message(filters.command("test_premium") & filters.private)
    async def test_premium_command(client, message):
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
        user_client = teleshare.clients[phone]
        await user_client.send_message(
            message.chat.id,
            "Teste com emoji premium 🔥",
            entities=[{"type": "custom_emoji", "offset": 19, "length": 2, "custom_emoji_id": "5334725814040674667"}]  # Usando dict em vez de MessageEntityCustomEmoji
        )
        await message.reply("Mensagem de teste enviada!")

    @client.on_message(filters.command("code") & filters.private)
    async def code_command(client: Client, message: Message):
        """Comando para enviar o código de autenticação"""
        user_id = message.from_user.id
        if user_id not in user_states or user_states[user_id]["state"] != "waiting_auth":
            await message.reply("Nenhum processo de conexão pendente. Use /connect primeiro.")
            return
    
        if len(message.command) < 3:
            await message.reply("Uso: /code <telefone> aa<código>")
            return
    
        phone = message.command[1]
        code = message.command[2].replace("aa", "").strip()
    
        state = user_states[user_id]
        if state["phone"] != phone:
            await message.reply("Número de telefone inválido para este processo de conexão.")
            return
    
        try:
            await state["client"].sign_in(phone, state["phone_code_hash"], code)
            await setup_message_handlers(state["client"], storage)
            state["client"].teleshare = state["teleshare"]
            state["teleshare"].clients[phone] = state["client"]
            await message.reply(f"Conta {phone} conectada com sucesso!")
            logger.info(f"Cliente autenticado para {phone} via /code")
            del user_states[user_id]
        except Exception as e:
            if "Two-steps verification is enabled" in str(e).lower():
                await message.reply(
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
            else:
                await message.reply(f"Erro ao conectar {phone}: {e}")
                if state["client"].is_connected:
                    await state["client"].stop()
                state["teleshare"].clients.pop(phone, None)
                del user_states[user_id]

    logger.info("Handlers de comandos configurados com sucesso")

    # Função de teste para emoji premium
    @client.on_message(filters.command("test_premium") & filters.private)
    async def test_premium_command(client, message):
        """Testa o envio de mensagens com recursos premium como emojis e formatações"""
        phone = None
        for p in teleshare.clients.keys():
            me = await teleshare.clients[p].get_me()
            if me.id == message.from_user.id:
                phone = p
                break
    
        if not phone:
            await message.reply("Conecte uma conta primeiro com /connect.")
            return
    
        user_client = teleshare.clients[phone]
    
        # Teste 1: Emoji premium simples
        await user_client.send_message(
            message.chat.id,
            "Teste com emoji premium 🔥",
            entities=[{
                "type": "custom_emoji", 
                "offset": 19, 
                "length": 2, 
                "custom_emoji_id": "5334725814040674667"
            }]
        )
    
        # Teste 2: Emoji premium com formatação de texto
        await user_client.send_message(
            message.chat.id,
            "Teste com formatação **negrito** e emoji premium 🔥",
            entities=[
                {"type": "bold", "offset": 19, "length": 8},
                {"type": "custom_emoji", "offset": 38, "length": 2, "custom_emoji_id": "5334725814040674667"}
            ]
        )
    
        # Teste 3: Múltiplos emojis premium com diferentes formatações
        await user_client.send_message(
            message.chat.id,
            "Texto normal, *itálico* com emoji premium 🔥 e __sublinhado__ com outro emoji premium 🎮",
            entities=[
                {"type": "italic", "offset": 13, "length": 8},
                {"type": "custom_emoji", "offset": 33, "length": 2, "custom_emoji_id": "5334725814040674667"},
                {"type": "underline", "offset": 40, "length": 11},
                {"type": "custom_emoji", "offset": 68, "length": 2, "custom_emoji_id": "5258939068445797192"}
            ]
        )
    
        await message.reply("Testes de mensagem com emojis premium e formatações enviados!")