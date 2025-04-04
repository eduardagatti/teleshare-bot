# handlers/messages.py
import logging
import io
import os
import asyncio
from telethon import TelegramClient, events
from telethon.tl.types import InputMediaPhoto, InputMediaDocument
from utils.filters import should_filter_message, filter_by_keyword
from utils.transformations import apply_text_transformations, apply_image_transformations

logger = logging.getLogger(__name__)

async def setup_message_handlers(client, storage):
    """Configura os manipuladores de mensagens para redirecionamento"""
    # Obter número de telefone associado ao cliente
    phone = None
    for p, c in client.teleshare.clients.items():
        if c == client:
            phone = p
            break
    
    if not phone:
        logger.error("Cliente não associado a nenhum número de telefone")
        return
    
    # Obter todos os chats de origem de todos os redirecionamentos para este cliente
    all_source_ids = set()
    for redir_id, config in storage.get_redirections(phone).items():
        all_source_ids.update([int(chat_id) for chat_id in config.get("sources", [])])

    if not all_source_ids:
        logger.warning(f"Nenhum chat de origem configurado para o cliente {phone}")
        return
    
    # Configurar o handler para novas mensagens
    @client.on(events.NewMessage)
    async def handle_new_message(event):
        """Processa novas mensagens e as redireciona conforme configurado"""
        try:
            # Verificar se a mensagem vem de um chat de origem monitorado
            chat_id = event.chat_id
            chat_id_str = str(chat_id)
            
            # Ajustar formato para mega-grupos/canais
            if chat_id < 0 and not chat_id_str.startswith("-100") and abs(chat_id) > 1000000000:
                chat_id_str = f"-100{abs(chat_id)}"
            
            # Verificar se o chat está na lista de origens
            if chat_id not in all_source_ids:
                return
            
            # Buscar configurações de redirecionamento
            redirections = storage.get_redirections(phone)
            if not redirections:
                return
            
            for redirection_id, config in redirections.items():
                if not config.get("active", True):
                    continue
                
                # Verificar se o chat de origem está nas fontes configuradas
                if chat_id_str not in config["sources"]:
                    continue
                
                # Aplicar filtros de tipo de mensagem
                if await should_filter_message(event.message, config.get("filters", {})):
                    logger.debug(f"Mensagem de {chat_id_str} filtrada por tipo em '{redirection_id}'")
                    continue
                
                # Aplicar filtros de palavras-chave (whitelist/blacklist)
                whitelist = config.get("whitelist", [])
                blacklist = config.get("blacklist", [])
                if await filter_by_keyword(event.message, whitelist, blacklist):
                    logger.debug(f"Mensagem de {chat_id_str} filtrada por palavra-chave em '{redirection_id}'")
                    continue
                
                # Preparar texto e aplicar transformações, se configuradas
                text = event.message.text or event.message.caption or ""
                transformations = config.get("transformations", {})
                if transformations.get("text") and text:
                    text = await apply_text_transformations(text, transformations["text"])
                
                # Processar mídia (foto, vídeo, etc.) com transformações, se aplicável
                media = None
                temp_file = None
                
                try:
                    # Para cada destino, enviar a mensagem
                    for dest_id in config["destinations"]:
                        dest_id_int = int(dest_id)
                        try:
                            # Se tem mídia, processa e envia
                            if event.message.media:
                                # Para fotos, pode aplicar marca d'água
                                if hasattr(event.message.media, 'photo'):
                                    # Baixar a foto
                                    temp_file = await client.download_media(event.message.media)
                                    
                                    # Aplicar marca d'água se configurada
                                    if "watermark" in transformations:
                                        temp_file = apply_image_transformations(temp_file, transformations["watermark"])
                                    
                                    # Enviar a foto com ou sem legenda
                                    await client.send_file(
                                        dest_id_int,
                                        temp_file,
                                        caption=text if text else None,
                                        silent=True
                                    )
                                else:
                                    # Para outros tipos de mídia, manter original
                                    await client.send_file(
                                        dest_id_int,
                                        event.message.media,
                                        caption=text if text else None,
                                        silent=True
                                    )
                            elif text:
                                # Se só tem texto, enviar mensagem de texto
                                await client.send_message(
                                    dest_id_int,
                                    text,
                                    link_preview=False,
                                    silent=True
                                )
                            
                            logger.info(f"Mensagem redirecionada de {chat_id_str} para {dest_id} em '{redirection_id}'")
                            
                            # Adicionar pequeno atraso para evitar flood
                            await asyncio.sleep(0.5)
                            
                        except Exception as e:
                            logger.error(f"Erro ao redirecionar para {dest_id} em '{redirection_id}': {e}")
                
                finally:
                    # Limpar recursos temporários
                    if temp_file and os.path.exists(temp_file):
                        try:
                            os.remove(temp_file)
                        except Exception as e:
                            logger.error(f"Erro ao remover arquivo temporário {temp_file}: {e}")
                
        except Exception as e:
            logger.error(f"Erro geral ao processar mensagem: {e}")
    
    logger.info(f"Manipuladores de mensagens configurados para {phone}")