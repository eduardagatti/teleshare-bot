# handlers/messages.py
import logging
from telethon import events

logger = logging.getLogger(__name__)

async def setup_message_handlers(client, storage):
    """Configura os manipuladores de mensagens para redirecionamento"""
    logger.info("Iniciando configuração dos handlers de mensagens")
    
    # Obter número de telefone associado ao cliente
    phone = None
    for p, c in client.teleshare.clients.items():
        if c == client:
            phone = p
            break
    
    if not phone:
        logger.error("Cliente não associado a nenhum número de telefone")
        return
    
    logger.info(f"Configurando handlers para o cliente {phone}")
    
    # Obter todos os chats de origem para este cliente
    all_source_ids = set()
    for redir_id, config in storage.get_redirections(phone).items():
        all_source_ids.update([int(chat_id) for chat_id in config.get("sources", [])])
    
    if not all_source_ids:
        logger.warning(f"Nenhum chat de origem configurado para o cliente {phone}")
        return None  # Retorna None pra indicar que não foi configurado
    
    logger.info(f"Chats de origem monitorados para {phone}: {all_source_ids}")
    
    @client.on(events.NewMessage)
    async def handle_new_message(event):
        chat_id = event.chat_id
        chat_id_str = str(chat_id)
        logger.info(f"Recebida mensagem do chat {chat_id_str}")
        
        if chat_id < 0 and not chat_id_str.startswith("-100") and abs(chat_id) > 1000000000:
            chat_id_str = f"-100{abs(chat_id)}"
        
        if chat_id not in all_source_ids:
            logger.info(f"Chat {chat_id} não está em {all_source_ids}, ignorando")
            return
        
        redirections = storage.get_redirections(phone)
        for redirection_id, config in redirections.items():
            if not config.get("active", True) or chat_id_str not in config["sources"]:
                continue
            
            text = event.message.text or event.message.caption or ""
            for dest_id in config["destinations"]:
                dest_id_int = int(dest_id)
                try:
                    if text:
                        await client.send_message(dest_id_int, text, silent=True)
                        logger.info(f"Mensagem redirecionada de {chat_id_str} para {dest_id} em '{redirection_id}'")
                except Exception as e:
                    logger.error(f"Erro ao redirecionar para {dest_id} em '{redirection_id}': {e}")
    
    logger.info(f"Manipuladores de mensagens configurados com sucesso para {phone}")
    return handle_new_message  # Retorna o handler pra reuso