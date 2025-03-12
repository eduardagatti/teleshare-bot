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

# Função para verificar se mensagem contém recursos premium
def has_premium_features(message):
    # Verificar entidades
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            # Obter o tipo da entidade
            entity_type = getattr(entity, 'type', None) or entity.__class__.__name__
            # Verificar tipos específicos de premium
            if any(premium_type in str(entity_type).lower() for premium_type in [
                'custom_emoji', 'emoji', 'effect', 'format', 'texteffect', 'glow', 'highlight'
            ]):
                return True
    
    # Verificar se há reações
    if hasattr(message, 'reactions') and message.reactions:
        return True
        
    # Verificar se há atributos específicos do Telegram Premium no texto
    if hasattr(message, 'text') and message.text:
        # Verificar caracteres especiais ou padrões que podem indicar formatação premium
        if any(char in message.text for char in ['️', '⃣', '️']):
            return True
    
    return False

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
                            first_msg = album_messages[0][0]
                            
                            # Verificar se a legenda tem recursos premium
                            premium_caption = False
                            if first_msg.text and has_premium_features(first_msg):
                                caption = first_msg.text
                                premium_caption = True
                            else:
                                if first_msg.text:
                                    if config.get("transformations", {}).get("text"):
                                        caption = await apply_text_transformations(first_msg.text, config["transformations"]["text"])
                                    else:
                                        caption = first_msg.text
                            
                            for idx, (album_msg, _) in enumerate(album_messages):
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
                            
                            # Enviar o álbum com ou sem entidades premium
                            try:
                                if premium_caption:
                                    # Para legenda com recursos premium, tentar enviar sem modificação
                                    sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        parse_mode=None,  # Importante: sem parse_mode para preservar formatação
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                        album=True
                                    )
                                    logger.info(f"Álbum com legenda premium enviado para {dest_id}")
                                else:
                                    # Se a primeira mensagem tem entidades de formatação normais
                                    if hasattr(first_msg, 'entities') and first_msg.entities:
                                        sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            formatting_entities=first_msg.entities,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                            album=True
                                        )
                                    else:
                                        # Envio normal
                                        sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None,
                                            album=True
                                        )
                            except Exception as e:
                                logger.error(f"Erro ao enviar álbum com formatação especial: {e}")
                                # Fallback para envio normal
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
                    # Verificar se a mensagem contém recursos premium
                    is_premium = has_premium_features(message)
                    
                    # Tratar texto puro (sem mídia)
                    if message.text and not message.media:
                        # Para mensagens premium, tentamos enviar o texto original para manter os recursos
                        if is_premium:
                            try:
                                # Enviar texto exatamente como recebido, sem transformações
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    message.text,  # Sempre usar o texto original
                                    parse_mode=None,  # Importante: desativar qualquer processamento do texto
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                                logger.info(f"Texto com recursos premium enviado para {dest_id} via {redir_id}")
                            except Exception as e:
                                logger.error(f"Erro ao enviar texto premium: {e}")
                                # Fallback: tentar com entidades, se disponíveis
                                if hasattr(message, 'entities') and message.entities:
                                    sent_message = await client.send_message(
                                        int(dest_id),
                                        message.text,
                                        formatting_entities=message.entities,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                                else:
                                    # Último recurso: enviar como texto simples
                                    sent_message = await client.send_message(
                                        int(dest_id),
                                        message.text,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                        else:
                            # Mensagem normal, aplicar transformações normalmente
                            if config.get("transformations", {}).get("text"):
                                transformed_text = await apply_text_transformations(message.text, config["transformations"]["text"])
                            else:
                                transformed_text = message.text
                            
                            # Se a mensagem tem entidades de formatação normais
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
                        logger.info(f"Texto enviado para {dest_id} via {redir_id}")
                    
                    # Tratar mídia
                    elif message.media:
                        # Verificar se a legenda contém recursos premium
                        premium_caption = False
                        if message.text and is_premium:
                            premium_caption = True
                            caption = message.text  # Usar texto original sem transformações
                        else:
                            # Processar legenda normalmente
                            if message.text:
                                if config.get("transformations", {}).get("text"):
                                    caption = await apply_text_transformations(message.text, config["transformations"]["text"])
                                else:
                                    caption = message.text
                            else:
                                caption = None
                        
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
                                
                                # Enviar com marca d'água, respeitando recursos premium na legenda
                                if premium_caption:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        parse_mode=None,  # Sem parse mode para preservar formatação premium
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                                else:
                                    # Se não for premium mas tiver entidades normais
                                    if hasattr(message, 'entities') and message.entities:
                                        sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            formatting_entities=message.entities,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                        )
                                    else:
                                        sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                        )
                                logger.info(f"Imagem com marca d'água enviada para {dest_id} via {redir_id}")
                            except Exception as e:
                                logger.error(f"Erro ao aplicar marca d'água: {e}")
                                # Fallback para envio normal se houver erro
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    parse_mode=None if premium_caption else 'md',
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                        else:
                            # Envio normal sem marca d'água, respeitando formatação premium
                            if premium_caption:
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    parse_mode=None,  # Sem parse mode para preservar formatação premium
                                    reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                )
                            else:
                                # Se não for premium mas tiver entidades normais
                                if hasattr(message, 'entities') and message.entities:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=message.entities,
                                        reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                                    )
                                else:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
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
    
        # Verificar se a mensagem contém recursos premium
        is_premium = has_premium_features(message)
    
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
                            
                                # Verificar se a legenda contém recursos premium
                                premium_caption = False
                                if message.text and is_premium:
                                    premium_caption = True
                                    caption = message.text  # Usar texto original sem transformações
                                else:
                                    # Processar legenda normalmente
                                    if message.text:
                                        if config.get("transformations", {}).get("text"):
                                           caption = await apply_text_transformations(message.text, config["transformations"]["text"])
                                        else:
                                             caption = message.text
                                    else:
                                        caption = None
                            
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
                            
                                # Reenviar o álbum completo, respeitando recursos premium
                                try:
                                    if premium_caption:
                                        new_sent_messages = await client.send_file(
                                            int(dest_id),
                                            file=files,
                                            caption=caption,
                                            parse_mode=None,  # Sem parse mode para preservar recursos premium
                                            album=True
                                        )
                                    else:
                                        # Se a mensagem tem entidades de formatação normais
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
                                    logger.error(f"Erro ao reenviar álbum editado: {e}")
                                    # Fallback para envio normal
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
                            # Para mensagens premium, precisamos recriar a mensagem
                            if is_premium:
                                # Excluir a mensagem existente e criar uma nova
                                try:
                                    # Primeiro excluir a mensagem antiga
                                    await client.delete_messages(int(dest_id), [sent_msg_id])
                                
                                    # Enviar nova mensagem com o conteúdo premium preservado
                                    new_sent_message = await client.send_message(
                                        int(dest_id),
                                        message.text,  # Usar texto original sem transformações
                                        parse_mode=None,  # Desativar parse_mode para preservar formatação
                                        reply_to=None  # Não podemos manter a referência original
                                    )
                                
                                    # Atualizar o rastreamento
                                    redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                                    logger.info(f"Mensagem premium recriada em {dest_id}")
                                except Exception as e:
                                    logger.error(f"Erro ao recriar mensagem premium: {e}")
                                    # Tentar editar diretamente como fallback
                                    await client.edit_message(
                                        int(dest_id),
                                        sent_msg_id,
                                        message.text  # Usar texto original
                                    )
                            else:
                                # Edição normal para mensagens sem recursos premium
                                if config.get("transformations", {}).get("text"):
                                    transformed_text = await apply_text_transformations(message.text, config["transformations"]["text"])
                                else:
                                    transformed_text = message.text
                            
                                # Se a mensagem tem entidades de formatação normais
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
                                logger.info(f"Mensagem {sent_msg_id} editada em {dest_id}")
                        elif message.media:
                            # Para mídia com legenda premium ou mídia alterada, sempre reenviar
                            # Verificar se a legenda contém recursos premium
                            premium_caption = False
                            if message.text and is_premium:
                                premium_caption = True
                                caption = message.text  # Usar texto original sem transformações
                            else:
                                # Processar legenda normalmente
                                if message.text:
                                    if config.get("transformations", {}).get("text"):
                                        caption = await apply_text_transformations(message.text, config["transformations"]["text"])
                                    else:
                                        caption = message.text
                                else:
                                    caption = None
                        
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
                                
                                    # Enviar com marca d'água e preservando formatação premium
                                    if premium_caption:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            parse_mode=None,  # Sem parse mode para preservar formatação premium
                                            reply_to=None  # Não podemos manter a referência original
                                        )
                                    else:
                                        # Se a mensagem tem entidades de formatação normais
                                        if hasattr(message, 'entities') and message.entities:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=watermarked_image,
                                                caption=caption,
                                                formatting_entities=message.entities
                                            )
                                        else:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=watermarked_image,
                                                caption=caption
                                            )
                                    logger.info(f"Imagem editada com marca d'água reenviada para {dest_id}")
                                except Exception as e:
                                    logger.error(f"Erro ao aplicar marca d'água em imagem editada: {e}")
                                    # Fallback para envio normal
                                    if premium_caption:
                                       new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=message.media,
                                            caption=caption,
                                            parse_mode=None  # Sem parse mode para preservar formatação premium
                                        )
                                    else:
                                        # Se a mensagem tem entidades de formatação normais
                                        if hasattr(message, 'entities') and message.entities:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=message.media,
                                                caption=caption,
                                                formatting_entities=message.entities
                                            )
                                        else:
                                            new_sent_message = await client.send_file(
                                                int(dest_id),
                                                file=message.media,
                                                caption=caption
                                            )
                            else:
                                # Enviar mídia sem marca d'água, preservando formatação premium
                                if premium_caption:
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        parse_mode=None  # Sem parse mode para preservar formatação premium
                                    )
                                else:
                                    # Se a mensagem tem entidades de formatação normais
                                    if hasattr(message, 'entities') and message.entities:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=message.media,
                                            caption=caption,
                                            formatting_entities=message.entities
                                        )
                                    else:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=message.media,
                                            caption=caption
                                       )
                        
                            # Excluir a mensagem antiga
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                        
                            # Atualizar o rastreamento
                            redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                            logger.info(f"Mídia editada reenviada para {dest_id} como {new_sent_message.id} via {redir_id}")
                    except Exception as e:
                        logger.error(f"Erro ao editar mensagem {sent_msg_id} em {dest_id}: {e}")

    logger.info("Manipuladores de mensagens configurados com sucesso")