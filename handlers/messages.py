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

# Dicionário para rastrear mensagens redirecionadas: {chat_origem: {msg_id_origem: {chat_destino: msg_id_destino}}}
redirected_messages = {}

# Dicionário para rastrear mensagens de álbum pendentes
albums_pending = defaultdict(list)

# Função para verificar se mensagem contém recursos premium (foco em emojis customizados e efeitos)
def has_premium_features(message):
    """
    Verifica se a mensagem contém recursos premium, como emojis customizados ou efeitos.
    Retorna True se houver entidades premium específicas.
    """
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            entity_type = getattr(entity, 'type', None) or entity.__class__.__name__
            # Foco em CustomEmoji e efeitos premium
            if 'CustomEmoji' in str(entity_type) or 'TextEffect' in str(entity_type):
                logger.info(f"Recurso premium detectado: {entity_type}")
                return True
    return False

async def notify_bot(bot_client, user_id, message):
    """Envia uma notificação ao usuário via bot"""
    try:
        await bot_client.send_message(user_id, message)
    except Exception as e:
        logger.error(f"Erro ao enviar notificação ao bot para {user_id}: {e}")

async def setup_message_handlers(client, storage, bot_client=None):
    logger.info("Configurando manipuladores de mensagens para o cliente")
    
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
        
        # Ignorar apenas se for mensagem do bot no destino
        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                logger.info(f"Mensagem ignorada: enviada pelo bot no destino {chat_id} via {redir_id}")
                return
        
        message = event.message
        logger.info(f"Processando mensagem de chat_id: {chat_id}")
        
        # Verificar se a mensagem faz parte de um grupo de mídia (álbum)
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
            
            # Rastrear mensagens redirecionadas
            if chat_id not in redirected_messages:
                redirected_messages[chat_id] = {}
            
            # Se a mensagem faz parte de um álbum, armazenar para processamento posterior
            if grouped_id:
                album_key = f"{chat_id}_{grouped_id}_{redir_id}"
                albums_pending[album_key].append((message, config))
                
                # Esperar um pouco para coletar todas as mensagens do álbum
                await asyncio.sleep(0.5)
                
                # Verificar se já processamos este álbum
                if f"{album_key}_processed" in albums_pending:
                    continue
                    
                # Marcar como processado para evitar duplicações
                albums_pending[f"{album_key}_processed"] = True
                
                # Processar o álbum
                album_messages = albums_pending[album_key]
                
                # Se tivermos mensagens suficientes no álbum, enviar como grupo
                if len(album_messages) >= 1:  # Processar mesmo com uma única mídia, se necessário
                    for dest_id in config["destinations"]:
                        try:
                            # Preparar arquivos e legenda
                            files = []
                            caption = None
                            entities = None
                            caption_msg = None
                            for msg, _ in album_messages:
                                if msg.text:  # Usa a primeira mensagem com texto como base para a legenda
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
                            
                            # Enviar o álbum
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
                            
                            # Atualizar o rastreamento
                            for idx, (album_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][album_msg.id] = redirected_messages[chat_id].get(album_msg.id, {})
                                if isinstance(sent_messages, list):
                                    if idx < len(sent_messages):
                                        redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages[idx].id
                                else:
                                    redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages.id
                        
                        except ChatRestrictedError as e:
                            error_msg = f"Você não tem acesso a este chat ({dest_id})"
                            logger.warning(f"Chat restrito {dest_id} ignorado: {e}")
                            if bot_client:
                                await notify_bot(bot_client, user_id, error_msg)
                            continue
                        
                        except Exception as e:
                            logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")
                            error_msg = f"Ocorreu um erro ao enviar mensagem em: {dest_id}, este chat não está mais entre nós 👻"
                            if bot_client:
                                await notify_bot(bot_client, user_id, error_msg)
                            # Fallback para envio sem legenda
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
                        
                        # Remover a chave do álbum apenas após o último destino
                        if dest_id == config["destinations"][-1]:
                            del albums_pending[album_key]
                    continue
            
            # Processamento para mensagens individuais
            for dest_id in config["destinations"]:
                try:
                    is_premium = has_premium_features(message)
                    entities = message.entities if hasattr(message, 'entities') else None
                    
                    # Texto puro
                    if message.text and not message.media:
                        if is_premium or entities:
                            sent_message = await client.send_message(
                                int(dest_id),
                                message.text,
                                formatting_entities=entities,
                                parse_mode=None if is_premium else 'md',
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                            logger.info(f"Mensagem premium enviada como nova para {dest_id} via {redir_id}")
                        else:
                            transformed_text = await apply_text_transformations(
                                message.text, config.get("transformations", {}).get("text", {})
                            ) if config.get("transformations", {}).get("text") else message.text
                            sent_message = await client.send_message(
                                int(dest_id),
                                transformed_text,
                                formatting_entities=entities if entities else None,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        logger.info(f"Texto enviado para {dest_id} via {redir_id}")
                    
                    # Mídia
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
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=watermarked_image,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None if premium_caption else 'md',
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                                logger.info(f"Imagem com marca d'água enviada para {dest_id} via {redir_id}")
                            except Exception as e:
                                logger.error(f"Erro ao aplicar marca d'água: {e}")
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None if premium_caption else 'md',
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                        else:
                            sent_message = await client.send_file(
                                int(dest_id),
                                file=message.media,
                                caption=caption,
                                formatting_entities=entities if entities else None,
                                parse_mode=None if premium_caption else 'md',
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        
                        if hasattr(message.media, 'photo'):
                            logger.info(f"Foto enviada para {dest_id} via {redir_id}")
                        elif hasattr(message.media, 'document'):
                            doc = message.media.document
                            if any(attr.__class__.__name__ == 'DocumentAttributeSticker' for attr in doc.attributes):
                                logger.info(f"Sticker enviado para {dest_id} via {redir_id}")
                            elif any(attr.__class__.__name__ == 'DocumentAttributeVideo' for attr in doc.attributes):
                                logger.info(f"Vídeo enviado para {dest_id} via {redir_id}")
                            elif any(attr.__class__.__name__ == 'DocumentAttributeAudio' for attr in doc.attributes):
                                logger.info(f"Áudio enviado para {dest_id} via {redir_id}")
                            else:
                                logger.info(f"Documento enviado para {dest_id} via {redir_id}")
                        else:
                            logger.info(f"Mídia enviada para {dest_id} via {redir_id}")
                    
                    # Armazenar o mapeamento
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id
                
                except ChatRestrictedError as e:
                    error_msg = f"Você não tem acesso a este chat ({dest_id})"
                    logger.warning(f"Chat restrito {dest_id} ignorado: {e}")
                    if bot_client:
                        await notify_bot(bot_client, user_id, error_msg)
                    continue
                
                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")
                    error_msg = f"Ocorreu um erro ao enviar mensagem em: {dest_id}, este chat não está mais entre nós 👻"
                    if bot_client:
                        await notify_bot(bot_client, user_id, error_msg)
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
                                            parse_mode=None if premium_caption else 'md',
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
                                    parse_mode=None if is_premium else 'md',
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