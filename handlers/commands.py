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
                                                                    "watermark", "config", "chats", "test_premium", "code"]):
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
                    # Tentativa de login com o código
                    await state["client"].sign_in(state["phone"], code)
                    await setup_message_handlers(state["client"], storage)
                    state["teleshare"].clients[state["phone"]] = state["client"]
                    await event.respond(f"Conexão bem-sucedida para {state['phone']}!")
                    logger.info(f"Cliente autenticado para {state['phone']}")
                    del user_states[user_id]
                except SessionPasswordNeededError:
                    # Se precisar de 2FA, muda o estado sem parar o cliente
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
            except Exception as e:
                state["attempts"] = state.get("attempts", 0) + 1
                if "code expired" in str(e).lower():
                    await event.respond(
                        "O código expirou. "
                        "Use /connect novamente para receber um novo código."
                    )
                    if state["client"].is_connected():
                        await state["client"].disconnect()
                    del user_states[user_id]
                elif "invalid" in str(e).lower() and "code" in str(e).lower():
                    await event.respond(
                        "O código digitado é inválido. "
                        "Verifique se copiou o código correto, adicione o prefixo 'aa' (ex.: aa12345) e tente novamente. "
                        "Use /connect para receber um novo código, se necessário."
                    )
                else:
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
        
        # Manipuladores para outros estados seguem aqui...
        # [Manter o código para outros estados como configuração de filtros, listas, etc.]
        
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
            "/chats - Listar chats disponíveis\n\n"
            "**⚠️ Limitações conhecidas:**\n"
            "• Não é possível encaminhar mensagens que combinam formatação de texto (negrito, itálico) com emojis premium\n"
            "• Emojis premium simples são suportados, mas não quando combinados com outras formatações"
        )
        await event.respond(help_text)
    
    # Comando /connect
    @client.on(events.NewMessage(pattern="/connect"))
    async def connect_command(event):
        """Comando para conectar conta do Telegram"""
        if not event.is_private:
            return
            
        user_id = event.sender_id
        
        # Limpar estado anterior se existir
        if user_id in user_states:
            if "client" in user_states[user_id]:
                try:
                    if user_states[user_id]["client"].is_connected():
                        await user_states[user_id]["client"].disconnect()
                except Exception as e:
                    logger.error(f"Erro ao desconectar cliente pendente: {e}")
            del user_states[user_id]
        
        # Verificar se um número de telefone foi fornecido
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
            # Cliente retornado para autenticação manual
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
                # Tentativa de login com o código
                await state["client"].sign_in(state["phone"], code)
                await setup_message_handlers(state["client"], storage)
                state["teleshare"].clients[phone] = state["client"]
                await event.respond(f"Conta {phone} conectada com sucesso!")
                logger.info(f"Cliente autenticado para {phone} via /code")
                del user_states[user_id]
            except SessionPasswordNeededError:
                # Se precisar de 2FA, muda o estado sem parar o cliente
                await event.respond(
                    "Sua conta requer autenticação de dois fatores. "
                    "Envie sua senha de 2FA (senha de confirmação) aqui. "
                    "Adicione o prefixo 'aa' antes da senha (ex.: aa1234).\n\n"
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
        except Exception as e:
            await event.respond(f"Erro ao conectar {phone}: {e}")
            if state["client"].is_connected():
                try:
                    await state["client"].disconnect()
                except Exception as e2:
                    logger.error(f"Erro ao desconectar cliente: {e2}")
            state["teleshare"].clients.pop(phone, None)
            del user_states[user_id]
            
    # [Adicionar os demais comandos - redirection, filters, transform, etc.]
    
    # Comando para testar emoji premium
    @client.on(events.NewMessage(pattern="/test_premium"))
    async def test_premium_command(event):
        """Testa o envio de mensagens com emojis premium"""
        if not event.is_private:
            return
            
        user_id = event.sender_id
        phone = None
        for p, c in teleshare.clients.items():
            try:
                me = await c.get_me()
                if me.id == user_id:
                    phone = p
                    break
            except:
                continue
                
        if not phone:
            await event.respond("Conecte uma conta primeiro com /connect.")
            return
        
        client = teleshare.clients[phone]
        
        await client.send_message(
            event.chat_id,
            "⚠️ Aviso sobre emojis premium:\n\n"
            "• Emojis premium simples são suportados\n"
            "• Não é possível combinar emojis premium com formatações de texto\n\n"
            "Este é um teste com emoji premium regular: 🔥"
        )
        
        await event.respond("Teste de mensagem com emoji enviado!")
    
    logger.info("Handlers de comandos configurados com sucesso")