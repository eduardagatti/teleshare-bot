import logging
from telethon import events
from utils.filters import should_filter_message, filter_by_keyword
from utils.transformations import apply_text_transformations, add_watermark_to_image
from io import BytesIO
from telethon.tl.custom import Message
from collections import defaultdict
import asyncio

logger = logging.getLogger(__name__)

# Dicionário para rastrear mensagens redirecionadas: {chat_origem: {msg_id_origem: {chat_destino: msg_id_destino}}}
redirected_messages = {}

# Dicionário para rastrear mensagens de álbum pendentes
albums_pending = defaultdict(list)

async def setup_message_handlers(client, storage):
    logger.info("Configurando manipuladores de mensagens para o cliente")
    
    @client.on(events.NewMessage)
    async def handle_new_message(event):
        logger.info(f"Nova mensagem recebida de chat_id: {event.chat_id}")
        chat_id = str(event.chat_id)
        
        me = await client.get_me()
        phone = me.phone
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
                if len(album_messages) > 1:
                    for dest_id in config["destinations"]:
                        try:
                            # Preparar arquivos e legenda (usar a legenda da primeira mensagem)
                            files = []
                            caption = None
                            
                            for idx, (album_msg, _) in enumerate(album_messages):
                                if idx == 0 and album_msg.text:
                                    if config.get("transformations", {}).get("text"):
                                        caption = await apply_text_transformations(album_msg.text, config["transformations"]["text"])
                                    else:
                                        caption = album_msg.text
                                
                                # Verificar se é uma imagem e se há watermark configurado
                                if hasattr(album_msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                    try:
                                        # Baixar a imagem
                                        image_bytes = await client.download_media(album_msg.media, bytes)
                                        # Aplicar marca d'água
                                        watermarked_image = await add_watermark_to_image(
                                            image_bytes, 
                                            config["transformations"]["watermark"]
                                        )
                                        # Usar a imagem com marca d'água
                                        files.append(watermarked_image)
                                        logger.info(f"Marca d'água aplicada a imagem em álbum")
                                    except Exception as e:
                                        logger.error(f"Erro ao aplicar marca d'água: {e}")
                                        files.append(album_msg.media)
                                else:
                                    files.append(album_msg.media)
                            
                            # Tentar enviar com entidades premium se disponíveis
                            try:
                                # Verificar se a mensagem original tem entidades formatadas
                                entities = None
                                first_msg = album_messages[0][0]
                                if hasattr(first_msg, 'entities') and first_msg.entities:
                                    entities = first_msg.entities
                                
                                # Enviar o álbum com entidades se disponíveis
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    caption=caption,
                                    formatting_entities=entities,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                    album=True
                                )
                            except Exception as e:
                                logger.error(f"Erro ao enviar álbum com entidades formatadas: {e}")
                                # Fallback para envio sem entidades formatadas
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    caption=caption,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                    album=True
                                )
                            
                            # Atualizar o rastreamento para todas as mensagens do álbum
                            for idx, (album_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][album_msg.id] = redirected_messages[chat_id].get(album_msg.id, {})
                                if isinstance(sent_messages, list):
                                    if idx < len(sent_messages):
                                        redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages[idx].id
                                else:
                                    redirected_messages[chat_id][album_msg.id][dest_id] = sent_messages.id
                            
                            logger.info(f"Álbum com {len(files)} mídia(s) enviado para {dest_id} via {redir_id}")
                        except Exception as e:
                            logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")
                    
                    # Limpar os dados do álbum processado
                    del albums_pending[album_key]
                    continue  # Pular o processamento individual
            
            # Processamento para mensagens individuais (sem grouped_id ou álbuns já processados)
            for dest_id in config["destinations"]:
                try:
                    # Tratar texto puro (sem mídia)
                    if message.text and not message.media:
                        if config.get("transformations", {}).get("text"):
                            transformed_text = await apply_text_transformations(message.text, config["transformations"]["text"])
                        else:
                            transformed_text = message.text
                            
                        # Tentar enviar com entidades premium se disponíveis
                        try:
                            # Verificar se a mensagem original tem entidades formatadas
                            if hasattr(message, 'entities') and message.entities:
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    transformed_text,
                                    formatting_entities=message.entities,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                            else:
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    transformed_text,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                        except Exception as e:
                            logger.error(f"Erro ao enviar mensagem com entidades formatadas: {e}")
                            # Fallback para envio sem entidades formatadas
                            sent_message = await client.send_message(
                                int(dest_id),
                                transformed_text,
                                reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                            )
                        
                        logger.info(f"Texto enviado para {dest_id} via {redir_id}")
                    
                    # Tratar mídia
                    elif message.media:
                        # Verificar se é uma imagem e se há watermark configurado
                        if hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                            try:
                                # Baixar a imagem
                                image_bytes = await client.download_media(message.media, bytes)
                                # Aplicar marca d'água
                                watermarked_image = await add_watermark_to_image(
                                    image_bytes, 
                                    config["transformations"]["watermark"]
                                )
                                
                                # Tentar enviar com entidades premium se disponíveis
                                try:
                                    # Verificar se a mensagem original tem entidades formatadas
                                    if hasattr(message, 'entities') and message.entities:
                                        sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=message.text if message.text else None,
                                            formatting_entities=message.entities,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                        )
                                    else:
                                        sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=message.text if message.text else None,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                        )
                                except Exception as e:
                                    logger.error(f"Erro ao enviar imagem com entidades formatadas: {e}")
                                    # Fallback para envio sem entidades formatadas
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=message.text if message.text else None,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                                
                                logger.info(f"Imagem com marca d'água enviada para {dest_id} via {redir_id}")
                            except Exception as e:
                                logger.error(f"Erro ao aplicar marca d'água: {e}")
                                # Fallback para envio normal se houver erro
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=message.text if message.text else None,
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                        else:
                            # Tentar enviar com entidades premium se disponíveis
                            try:
                                # Verificar se a mensagem original tem entidades formatadas
                                if hasattr(message, 'entities') and message.entities:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=message.text if message.text else None,
                                        formatting_entities=message.entities,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                                else:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=message.text if message.text else None,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                            except Exception as e:
                                logger.error(f"Erro ao enviar mídia com entidades formatadas: {e}")
                                # Fallback para envio sem entidades formatadas
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=message.text if message.text else None,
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
                    
                    # Armazenar o mapeamento da mensagem original para a redirecionada
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id
                
                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")
    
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
            
            # Se a mensagem deletada é de uma fonte
            for msg_id in event.deleted_ids:
                if msg_id in redirected_messages.get(chat_id, {}):
                    for dest_id, sent_msg_id in redirected_messages[chat_id][msg_id].items():
                        try:
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            logger.info(f"Mensagem {sent_msg_id} deletada em {dest_id} devido à exclusão em {chat_id}")
                        except Exception as e:
                            logger.error(f"Erro ao deletar mensagem {sent_msg_id} em {dest_id}: {e}")
                    # Remover do rastreamento após deletar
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
        
        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue
            
            # Se a mensagem editada é de uma fonte
            if message.id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_msg_id in redirected_messages[chat_id][message.id].items():
                    try:
                        # Verificar se a mensagem faz parte de um álbum
                        if grouped_id:
                            # Encontrar todas as mensagens deste álbum
                            album_messages = []
                            album_sent_ids = []
                            
                            # Buscar todas as mensagens do álbum no rastreamento
                            for src_msg_id, destinations in redirected_messages[chat_id].items():
                                if dest_id in destinations:
                                    # Recuperar a mensagem original
                                    try:
                                        src_msg = await client.get_messages(int(chat_id), ids=src_msg_id)
                                        if src_msg and getattr(src_msg, 'grouped_id', None) == grouped_id:
                                            album_messages.append(src_msg)
                                            album_sent_ids.append(destinations[dest_id])
                                    except Exception as e:
                                        logger.error(f"Erro ao recuperar mensagem original {src_msg_id}: {e}")
                            
                            if album_messages:
                                # Se temos mais de uma mensagem, reenviar todo o álbum
                                files = []
                                caption = None
                                
                                # Usar a legenda atualizada
                                if message.text:
                                    if config.get("transformations", {}).get("text"):
                                        caption = await apply_text_transformations(message.text, config["transformations"]["text"])
                                    else:
                                        caption = message.text
                                
                                # Obter a mídia de todas as mensagens do álbum
                                for msg in album_messages:
                                    # Verificar se é uma imagem e se há watermark configurado
                                    if hasattr(msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                        try:
                                            # Baixar a imagem
                                            image_bytes = await client.download_media(msg.media, bytes)
                                            # Aplicar marca d'água
                                            watermarked_image = await add_watermark_to_image(
                                                image_bytes, 
                                                config["transformations"]["watermark"]
                                            )
                                            # Usar a imagem com marca d'água
                                            files.append(watermarked_image)
                                            logger.info(f"Marca d'água aplicada a imagem em álbum editado")
                                        except Exception as e:
                                            logger.error(f"Erro ao aplicar marca d'água em álbum editado: {e}")
                                            files.append(msg.media)
                                    else:
                                        files.append(msg.media)
                                
                                # Tentar enviar com entidades premium se disponíveis
                                try:
                                    # Verificar se a mensagem editada tem entidades formatadas
                                    if hasattr(message, 'entities') and message.entities:
                                        new_sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            formatting_entities=message.entities,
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
                                    logger.error(f"Erro ao enviar álbum editado com entidades formatadas: {e}")
                                    # Fallback para envio sem entidades formatadas
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        album=True
                                    )
                                
                                # Excluir as mensagens antigas
                                await client.delete_messages(int(dest_id), album_sent_ids)
                                
                                # Atualizar o rastreamento
                                for idx, src_msg in enumerate(album_messages):
                                    if isinstance(new_sent_messages, list):
                                        if idx < len(new_sent_messages):
                                            redirected_messages[chat_id][src_msg.id][dest_id] = new_sent_messages[idx].id
                                    else:
                                        redirected_messages[chat_id][src_msg.id][dest_id] = new_sent_messages.id
                                
                                logger.info(f"Álbum editado reenviado para {dest_id} via {redir_id}")
                                continue
                        
                        # Tratamento para mensagens individuais (sem grouped_id)
                        if message.text and not message.media:
                            if config.get("transformations", {}).get("text"):
                                transformed_text = await apply_text_transformations(message.text, config["transformations"]["text"])
                            else:
                                transformed_text = message.text
                                
                            # Tentar editar com entidades premium se disponíveis
                            try:
                                # Verificar se a mensagem editada tem entidades formatadas
                                if hasattr(message, 'entities') and message.entities:
                                    await client.edit_message(
                                        int(dest_id),
                                        sent_msg_id,
                                        transformed_text,
                                        formatting_entities=message.entities
                                    )
                                else:
                                    await client.edit_message(
                                        int(dest_id),
                                        sent_msg_id,
                                        transformed_text
                                    )
                            except Exception as e:
                                logger.error(f"Erro ao editar mensagem com entidades formatadas: {e}")
                                # Fallback para edição sem entidades formatadas
                                await client.edit_message(
                                    int(dest_id),
                                    sent_msg_id,
                                    transformed_text
                                )
                                
                            logger.info(f"Mensagem {sent_msg_id} editada em {dest_id} com texto: {transformed_text}")
                        elif message.media:
                            # Verificar se é uma imagem e se há watermark configurado
                            if hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                try:
                                    # Baixar a imagem
                                    image_bytes = await client.download_media(message.media, bytes)
                                    # Aplicar marca d'água
                                    watermarked_image = await add_watermark_to_image(
                                        image_bytes, 
                                        config["transformations"]["watermark"]
                                    )
                                    
                                    # Tentar enviar com entidades premium se disponíveis
                                    try:
                                        # Verificar se a mensagem editada tem entidades formatadas
                                        if hasattr(message, 'entities') and message.entities:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=watermarked_image,
                                                caption=message.text if message.text else None,
                                                formatting_entities=message.entities
                                            )
                                        else:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=watermarked_image,
                                                caption=message.text if message.text else None
                                            )
                                    except Exception as e:
                                        logger.error(f"Erro ao enviar imagem editada com entidades formatadas: {e}")
                                        # Fallback para envio sem entidades formatadas
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=message.text if message.text else None
                                        )
                                        
                                    logger.info(f"Imagem editada com marca d'água reenviada para {dest_id}")
                                except Exception as e:
                                    logger.error(f"Erro ao aplicar marca d'água em imagem editada: {e}")
                                    # Fallback para envio normal
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=message.text if message.text else None
                                    )
                            else:
                                # Tentar enviar com entidades premium se disponíveis
                                try:
                                    # Verificar se a mensagem editada tem entidades formatadas
                                    if hasattr(message, 'entities') and message.entities:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=message.media,
                                            caption=message.text if message.text else None,
                                            formatting_entities=message.entities
                                        )
                                    else:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=message.media,
                                            caption=message.text if message.text else None
                                        )
                                except Exception as e:
                                    logger.error(f"Erro ao enviar mídia editada com entidades formatadas: {e}")
                                    # Fallback para envio sem entidades formatadas
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=message.text if message.text else None
                                    )
                            
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                            logger.info(f"Mídia editada reenviada para {dest_id} como {new_sent_message.id} via {redir_id}")
                    except Exception as e:
                        logger.error(f"Erro ao editar mensagem {sent_msg_id} em {dest_id}: {e}")

    logger.info("Manipuladores de mensagens configurados com sucesso")