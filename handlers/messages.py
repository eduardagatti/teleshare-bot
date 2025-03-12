import logging
from telethon import events
from utils.filters import should_filter_message, filter_by_keyword
from utils.transformations import apply_text_transformations, add_watermark_to_image
from io import BytesIO
from telethon.tl.custom import Message
from collections import defaultdict
import asyncio
from telethon.errors.rpcerrorlist import ChatRestrictedError

logger = logging.getLogger(__name__)

# Dicionário para rastrear mensagens redirecionadas
redirected_messages = {}

# Dicionário para rastrear mensagens de álbum pendentes
albums_pending = defaultdict(list)

def has_premium_features(message):
    """Verifica se a mensagem contém recursos premium."""
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            entity_type = getattr(entity, 'type', None) or entity.__class__.__name__
            if 'CustomEmoji' in str(entity_type) or 'TextEffect' in str(entity_type):
                logger.info(f"Recurso premium detectado: {entity_type}")
                return True
    return False

async def notify_bot(bot_client, user_identifier, message):
    """Envia uma notificação ao usuário via bot."""
    if not bot_client:
        logger.error("bot_client não fornecido para enviar notificação!")
        return
        
    try:
        # Tenta enviar diretamente para o ID fixo do bot (seu chat com o bot)
        await bot_client.send_message(7744741477, message)  # ID fixo do seu chat com o bot
        logger.info(f"Notificação enviada com sucesso para o administrador")
    except Exception as e:
        logger.error(f"Erro ao enviar notificação: {e}")

async def setup_message_handlers(client, storage, bot_client=None):
    logger.info(f"Configurando manipuladores de mensagens para o cliente. bot_client fornecido: {bot_client is not None}")
    
    @client.on(events.NewMessage)
    async def handle_new_message(event):
        logger.info(f"Nova mensagem recebida de chat_id: {event.chat_id}")
        chat_id = str(event.chat_id)
        
        me = await client.get_me()
        phone = me.phone
        user_id = me.id
        logger.info(f"Telefone do cliente: {phone}")
        
        redirections = storage.get_redirections(phone)
        if not redirections:
            logger.info(f"Sem redirecionamentos configurados para {phone}")
            return
        
        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                logger.info(f"Mensagem ignorada: enviada pelo bot no destino {chat_id} via {redir_id}")
                return
        
        message = event.message
        logger.info(f"Processando mensagem de chat_id: {chat_id}")
        
        grouped_id = getattr(message, 'grouped_id', None)
        
        for redir_id, config in redirections.items():
            logger.info(f"Verificando redirecionamento: {redir_id}")
            if not config.get("active", True):
                logger.info(f"Redirecionamento {redir_id} inativo")
                continue
            
            if chat_id not in config["sources"]:
                logger.info(f"chat_id {chat_id} não está nas fontes de {redir_id}: {config['sources']}")
                continue
            
            if await should_filter_message(message, config["filters"]):
                logger.info(f"Mensagem filtrada por tipo: {redir_id}")
                continue
            
            whitelist = config.get("whitelist", [])
            blacklist = config.get("blacklist", [])
            if await filter_by_keyword(message, whitelist, blacklist):
                logger.info(f"Mensagem filtrada por palavra-chave: {redir_id}")
                continue
            
            if chat_id not in redirected_messages:
                redirected_messages[chat_id] = {}
            
            if grouped_id:
                album_key = f"{chat_id}_{grouped_id}_{redir_id}"
                albums_pending[album_key].append((message, config))
                
                await asyncio.sleep(0.5)
                
                if f"{album_key}_processed" in albums_pending:
                    continue
                    
                albums_pending[f"{album_key}_processed"] = True
                
                album_messages = albums_pending[album_key]
                
                if len(album_messages) >= 1:
                    for dest_id in config["destinations"]:
                        try:
                            files = []
                            caption = None
                            entities = None
                            caption_msg = None
                            for msg, _ in album_messages:
                                if msg.text:
                                    caption_msg = msg
                                    caption = caption_msg.text
                                    entities = caption_msg.entities if hasattr(caption_msg, 'entities') else None
                                    if has_premium_features(caption_msg):
                                        caption = caption_msg.text
                                    elif config.get("transformations", {}).get("text"):
                                        caption = await apply_text_transformations(caption_msg.text, config["transformations"]["text"])
                                    break
                            
                            for album_msg, _ in album_messages:
                                if hasattr(album_msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                    try:
                                        image_bytes = await client.download_media(album_msg.media, bytes)
                                        watermarked_image = await add_watermark_to_image(
                                            image_bytes, 
                                            config["transformations"]["watermark"]
                                        )
                                        files.append(watermarked_image)
                                        logger.info(f"Marca d'água aplicada a imagem em álbum")
                                    except Exception as e:
                                        logger.error(f"Erro ao aplicar marca d'água: {e}")
                                        files.append(album_msg.media)
                                else:
                                    files.append(album_msg.media)
                            
                            sent_messages = await client.send_file(
                                int(dest_id),
                                file=files,
                                caption=caption,
                                formatting_entities=entities if entities else None,
                                parse_mode=None if (caption_msg and has_premium_features(caption_msg)) else 'md',
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                album=True
                            )
                            logger.info(f"Álbum com {len(files)} mídia(s) e legenda enviado para {dest_id} via {redir_id}")
                            
                            for idx, (album_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][album_msg.id] = redirected_messages[chat_id].get(album_msg.id, {})
                                if isinstance(sent_messages, list):
                                    if idx < len(sent_messages):
                                        redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages[idx].id
                                else:
                                    redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages.id
                        
                        except ChatRestrictedError as e:
                            error_msg = f"⚠️ ALERTA: Chat restrito ({dest_id}): {str(e)}"
                            logger.warning(f"Chat restrito {dest_id} ignorado: {e}")
                            if bot_client:
                                await notify_bot(bot_client, None, error_msg)
                            continue
                        
                        except Exception as e:
                            logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")
                            error_msg = f"⚠️ Ocorreu um erro ao enviar mensagem para o chat {dest_id}. Este chat parece estar inacessível: {str(e)}"
                            if bot_client:
                                await notify_bot(bot_client, None, error_msg)
                            try:
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                    album=True
                                )
                                logger.info(f"Álbum com {len(files)} mídia(s) enviado (sem legenda) para {dest_id} via {redir_id}")
                            except Exception as fallback_e:
                                logger.error(f"Fallback falhou para {dest_id}: {fallback_e}")
                                continue
                        
                        if dest_id == config["destinations"][-1]:
                            del albums_pending[album_key]
                    continue
            
            for dest_id in config["destinations"]:
                try:
                    is_premium = has_premium_features(message)
                    entities = message.entities if hasattr(message, 'entities') else None
                    
                    if message.text and not message.media:
                        if is_premium or entities:
                            sent_message = await client.send_message(
                                int(dest_id),
                                message.text,
                                formatting_entities=entities,
                                parse_mode=None,  # Importante: deve ser None para recursos premium
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                            logger.info(f"Mensagem premium enviada para {dest_id} via {redir_id}")
                        else:
                            text = message.text
                            if config.get("transformations", {}).get("text"):
                                text = await apply_text_transformations(text, config["transformations"]["text"])
                            sent_message = await client.send_message(
                                int(dest_id),
                                text,
                                parse_mode='md',
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                            logger.info(f"Mensagem de texto enviada para {dest_id} via {redir_id}")
                    
                    elif message.media:
                        if hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                            image_bytes = await client.download_media(message.media, bytes)
                            watermarked_image = await add_watermark_to_image(
                                image_bytes,
                                config["transformations"]["watermark"]
                            )
                            sent_message = await client.send_file(
                                int(dest_id),
                                file=watermarked_image,
                                caption=message.text,
                                parse_mode='md',
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                            logger.info(f"Imagem com marca d'água enviada para {dest_id} via {redir_id}")
                        else:
                            sent_message = await client.send_file(
                                int(dest_id),
                                file=message.media,
                                caption=message.text,
                                formatting_entities=entities if is_premium else None,
                                parse_mode=None,  # Importante: deve ser None para recursos premium
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                            logger.info(f"Mídia enviada para {dest_id} via {redir_id}")
                    
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id
                
                except ChatRestrictedError as e:
                    error_msg = f"⚠️ ALERTA: Chat restrito ({dest_id}): {str(e)}"
                    logger.warning(f"Chat restrito {dest_id} ignorado: {e}")
                    if bot_client:
                        await notify_bot(bot_client, None, error_msg)
                    continue
                
                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")
                    error_msg = f"⚠️ Ocorreu um erro ao enviar mensagem para o chat {dest_id}. Este chat parece estar inacessível: {str(e)}"
                    if bot_client:
                        await notify_bot(bot_client, None, error_msg)
                    continue
    
    @client.on(events.MessageDeleted)
    async def handle_deleted_message(event):
        logger.info(f"Mensagem deletada detectada nos chats: {event.deleted_ids}")
        chat_id = str(event.chat_id)
        
        me = await client.get_me()
        phone = me.phone
        
        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return
        
        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue
            
            for msg_id in event.deleted_ids:
                if msg_id in redirected_messages.get(chat_id, {}):
                    for dest_id, sent_msg_id in redirected_messages[chat_id][msg_id].items():
                        try:
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            logger.info(f"Mensagem {sent_msg_id} deletada em {dest_id} devido à exclusão em {chat_id}")
                        except Exception as e:
                            logger.error(f"Erro ao deletar mensagem {sent_msg_id} em {dest_id}: {e}")
                    del redirected_messages[chat_id][msg_id]
    
    @client.on(events.MessageEdited)
    async def handle_edited_message(event):
        logger.info(f"Mensagem editada detectada no chat_id: {event.chat_id}, msg_id: {event.message.id}")
        chat_id = str(event.chat_id)
    
        me = await client.get_me()
        phone = me.phone
    
        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return
    
        message = event.message
        grouped_id = getattr(message, 'grouped_id', None)
    
        is_premium = has_premium_features(message)
        entities = message.entities if hasattr(message, 'entities') else None
    
        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue
        
            if message.id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_msg_id in redirected_messages[chat_id][message.id].items():
                    try:
                        if grouped_id:
                            album_messages = []
                            album_sent_ids = []
                            for src_msg_id, destinations in redirected_messages[chat_id].items():
                                if dest_id in destinations:
                                    try:
                                        src_msg = await client.get_messages(int(chat_id), ids=src_msg_id)
                                        if src_msg and getattr(src_msg, 'grouped_id', None) == grouped_id:
                                            album_messages.append(src_msg)
                                            album_sent_ids.append(destinations[dest_id])
                                    except Exception as e:
                                        logger.error(f"Erro ao recuperar mensagem original {src_msg_id}: {e}")
                        
                            if album_messages:
                                files = []
                                caption = None
                                premium_caption = is_premium
                                if message.text:
                                    if premium_caption:
                                        caption = message.text
                                    else:
                                        caption = await apply_text_transformations(
                                            message.text, config.get("transformations", {}).get("text", {})
                                        ) if config.get("transform。故", {}).get("text") else message.text
                                
                                for msg in album_messages:
                                    if hasattr(msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                        try:
                                            image_bytes = await client.download_media(msg.media, bytes)
                                            watermarked_image = await add_watermark_to_image(
                                                image_bytes, config["transformations"]["watermark"]
                                            )
                                            files.append(watermarked_image)
                                            logger.info(f"Marca d'água aplicada a imagem em álbum editado")
                                        except Exception as e:
                                            logger.error(f"Erro ao aplicar marca d'água em álbum editado: {e}")
                                            files.append(msg.media)
                                    else:
                                        files.append(msg.media)
                                
                                try:
                                    if premium_caption or entities:
                                        new_sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            formatting_entities=entities,
                                            parse_mode=None,  # Importante: deve ser None para recursos premium
                                            album=True
                                        )
                                    else:
                                        new_sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            album=True
                                        )
                                except Exception as e:
                                    logger.error(f"Erro ao reenviar álbum editado: {e}")
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        album=True
                                    )
                                
                                await client.delete_messages(int(dest_id), album_sent_ids)
                                for idx, src_msg in enumerate(album_messages):
                                    if isinstance(new_sent_messages, list):
                                        if idx < len(new_sent_messages):
                                            redirected_messages[chat_id][src_msg.id][dest_id] = new_sent_messages[idx].id
                                    else:
                                        redirected_messages[chat_id][src_msg.id][dest_id] = new_sent_messages.id
                                
                                logger.info(f"Álbum editado reenviado para {dest_id} via {redir_id}")
                                continue
                        
                        if message.text and not message.media:
                            if is_premium or entities:
                                await client.delete_messages(int(dest_id), [sent_msg_id])
                                new_sent_message = await client.send_message(
                                    int(dest_id),
                                    message.text,
                                    formatting_entities=entities,
                                    parse_mode=None,  # Importante: deve ser None para recursos premium
                                    reply_to=None
                                )
                                redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                                logger.info(f"Mensagem premium recriada em {dest_id}")
                            else:
                                transformed_text = await apply_text_transformations(
                                    message.text, config.get("transformations", {}).get("text", {})
                                ) if config.get("transformations", {}).get("text") else message.text
                                await client.edit_message(
                                    int(dest_id),
                                    sent_msg_id,
                                    transformed_text,
                                    formatting_entities=entities if entities else None
                                )
                                logger.info(f"Mensagem {sent_msg_id} editada em {dest_id}")
                        elif message.media:
                            premium_caption = is_premium
                            caption = None
                            if message.text:
                                if premium_caption:
                                    caption = message.text
                                else:
                                    caption = await apply_text_transformations(
                                        message.text, config.get("transformations", {}).get("text", {})
                                    ) if config.get("transformations", {}).get("text") else message.text
                            
                            if hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                try:
                                    image_bytes = await client.download_media(message.media, bytes)
                                    watermarked_image = await add_watermark_to_image(
                                        image_bytes, config["transformations"]["watermark"]
                                    )
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None if premium_caption else 'md'
                                    )
                                    logger.info(f"Imagem editada com marca d'água reenviada para {dest_id}")
                                except Exception as e:
                                    logger.error(f"Erro ao aplicar marca d'água em imagem editada: {e}")
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None if premium_caption else 'md'
                                    )
                            else:
                                new_sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None if premium_caption else 'md'
                                )
                            
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                            logger.info(f"Mídia editada reenviada para {dest_id} como {new_sent_message.id} via {redir_id}")
                    except Exception as e:
                        logger.error(f"Erro ao editar mensagem {sent_msg_id} em {dest_id}: {e}")

    logger.info("Manipuladores de mensagens configurados com sucesso")