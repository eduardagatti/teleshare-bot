import logging
from telethon import events
from telethon.tl.types import (
    MessageEntityCustomEmoji,
    MessageEntityBold,
    MessageEntityItalic,
    MessageEntityStrike,
)
from utils.filters import should_filter_message, filter_by_keyword
from io import BytesIO
from collections import defaultdict
import asyncio
from PIL import Image, ImageDraw, ImageFont

# Configuração de logging
logger = logging.getLogger(__name__)

# Dicionário para rastrear mensagens redirecionadas: {chat_origem: {msg_id_origem: {chat_destino: msg_id_destino}}}
redirected_messages = {}

# Dicionário para rastrear mensagens de álbum pendentes
albums_pending = defaultdict(list)


# Função para verificar se mensagem contém recursos premium (foco em emojis customizados)
def has_premium_features(message):
    """Verifica se a mensagem contém recursos premium, como emojis customizados."""
    if hasattr(message, "entities") and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                logger.info(f"Emoji premium detectado: {entity}")
                return True
    return False


# Função para aplicar transformações ao texto
async def apply_text_transformations(text, transformations):
    """Aplica transformações ao texto da mensagem."""
    if not text or not transformations:
        return text

    result = text

    # Substituições simples
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result = result.replace(old, new)

    # Substituições com regex (se implementado no futuro)
    if "regex_replacements" in transformations:
        import re

        for pattern, repl in transformations["regex_replacements"]:
            try:
                result = re.sub(pattern, repl, result)
            except Exception as e:
                logger.error(f"Erro em regex {pattern}: {e}")

    # Formato personalizado (adicionar prefixo/sufixo)
    if "format" in transformations:
        format_template = transformations["format"]
        result = format_template.replace("[[Message.Text]]", result)

    return result


# Função para adicionar marca d'água a uma imagem
async def add_watermark_to_image(image_data, watermark_text):
    """Adiciona marca d'água a uma imagem."""
    try:
        image = Image.open(BytesIO(image_data))
        draw = ImageDraw.Draw(image)

        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                font = ImageFont.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36
                )
            except IOError:
                font = ImageFont.load_default()

        width, height = image.size
        try:
            text_bbox = draw.textbbox((0, 0), watermark_text, font=font)
            text_width = text_bbox[2] - text_bbox[0]
            text_height = text_bbox[3] - text_bbox[1]
        except AttributeError:
            text_width, text_height = draw.textsize(watermark_text, font=font)

        x = (width - text_width) / 2
        y = height - text_height - 10

        draw.text((x + 2, y + 2), watermark_text, font=font, fill=(0, 0, 0, 128))
        draw.text((x, y), watermark_text, font=font, fill=(255, 255, 255, 200))

        output = BytesIO()
        image.save(output, format="JPEG")
        output.name = "photo.jpg"
        output.seek(0)
        return output
    except Exception as e:
        logger.error(f"Erro ao adicionar marca d'água: {e}")
        output = BytesIO(image_data)
        output.name = "photo.jpg"
        output.seek(0)
        return output


# Substitua completamente a função adjust_entities com esta nova implementação

async def adjust_entities(original_text, transformed_text, entities):
    """Implementação melhorada para preservar emojis premium e formatação de texto."""
    if not entities:
        return None
        
    # Primeira etapa: identificar o que temos
    has_emoji = False
    has_formatting = False
    emoji_entities = []
    formatting_entities = []
    
    # Separar entidades de emoji premium das de formatação
    for entity in entities:
        if isinstance(entity, MessageEntityCustomEmoji):
            has_emoji = True
            emoji_entities.append(entity)
        elif isinstance(entity, (MessageEntityBold, MessageEntityItalic, MessageEntityStrike)):
            has_formatting = True
            formatting_entities.append(entity)
    
    # Se não temos nem emoji premium nem formatação, retorna None
    if not has_emoji and not has_formatting:
        return None
    
    # Caso 1: Apenas emojis premium sem formatação - ajuste simples sem mudanças de posição
    if has_emoji and not has_formatting:
        logger.info(f"Caso 1: Apenas emojis premium sem formatação")
        adjusted = []
        for entity in emoji_entities:
            adjusted.append(MessageEntityCustomEmoji(
                offset=entity.offset,
                length=entity.length,
                document_id=entity.document_id
            ))
            logger.info(f"Emoji premium mantido na posição original: offset={entity.offset}, document_id={entity.document_id}")
        return adjusted
    
    # Caso 2: Apenas formatação sem emojis premium
    if has_formatting and not has_emoji:
        logger.info(f"Caso 2: Apenas formatação sem emojis premium")
        
        adjusted = []
        # Criar mapeamento entre posições no texto original e texto limpo (sem **)
        pos_map = {}
        clean_pos = 0
        skip_count = 0
        
        for i in range(len(original_text)):
            # Detectar marcadores de formatação
            if i < len(original_text) - 1 and original_text[i:i+2] == "**":
                skip_count = 2  # Pular os próximos 2 caracteres (marcador completo)
            
            if skip_count > 0:
                skip_count -= 1
                continue
                
            pos_map[i] = clean_pos
            clean_pos += 1
        
        # Aplicar as entidades de formatação usando o mapeamento de posições
        for entity in formatting_entities:
            start_pos = entity.offset
            end_pos = entity.offset + entity.length
            
            # Encontrar as posições correspondentes no texto limpo
            if start_pos in pos_map and (end_pos - 1) in pos_map:
                new_start = pos_map[start_pos]
                new_end = pos_map[end_pos - 1] + 1
                new_length = new_end - new_start
                
                if isinstance(entity, MessageEntityBold):
                    adjusted.append(MessageEntityBold(
                        offset=new_start,
                        length=new_length
                    ))
                    logger.info(f"Formatação recriada: negrito de {new_start} a {new_start+new_length}")
                elif isinstance(entity, MessageEntityItalic):
                    adjusted.append(MessageEntityItalic(
                        offset=new_start,
                        length=new_length
                    ))
                elif isinstance(entity, MessageEntityStrike):
                    adjusted.append(MessageEntityStrike(
                        offset=new_start,
                        length=new_length
                    ))
                
        return adjusted
    
    # Caso 3: Combinação de emojis premium e formatação
    logger.info(f"Caso 3: Combinação de emojis premium e formatação")
    
    # Criar um mapeamento mais preciso entre posições no texto original e texto limpo
    pos_map = {}
    clean_text = ""
    i = 0
    clean_pos = 0
    
    while i < len(original_text):
        # Detectar marcadores de formatação
        if i < len(original_text) - 1 and original_text[i:i+2] == "**":
            i += 2  # Pular o marcador
            continue
        
        pos_map[i] = clean_pos
        clean_text += original_text[i]
        i += 1
        clean_pos += 1
    
    # Agora processamos todas as entidades usando o mapeamento preciso
    adjusted = []
    
    # Processa entidades de formatação
    for entity in formatting_entities:
        start_pos = entity.offset
        end_pos = entity.offset + entity.length
        
        # Encontrar posições mapeadas mais próximas
        new_start = None
        new_end = None
        
        # Encontrar o início mapeado
        for pos in range(start_pos, end_pos):
            if pos in pos_map:
                new_start = pos_map[pos]
                break
        
        # Encontrar o fim mapeado
        for pos in range(end_pos-1, start_pos-1, -1):
            if pos in pos_map:
                new_end = pos_map[pos] + 1
                break
        
        if new_start is not None and new_end is not None:
            new_length = new_end - new_start
            
            if isinstance(entity, MessageEntityBold):
                adjusted.append(MessageEntityBold(
                    offset=new_start,
                    length=new_length
                ))
                logger.info(f"Formatação recriada: negrito de {new_start} a {new_end}")
            elif isinstance(entity, MessageEntityItalic):
                adjusted.append(MessageEntityItalic(
                    offset=new_start,
                    length=new_length
                ))
            elif isinstance(entity, MessageEntityStrike):
                adjusted.append(MessageEntityStrike(
                    offset=new_start,
                    length=new_length
                ))
    
    # Processa emojis premium
    for entity in emoji_entities:
        start_pos = entity.offset
        
        # Encontrar a posição mapeada para o emoji
        new_offset = None
        
        # Tenta encontrar o offset exato
        if start_pos in pos_map:
            new_offset = pos_map[start_pos]
        else:
            # Se não encontrar, busca a posição mais próxima
            closest_pos = min(pos_map.keys(), key=lambda x: abs(x - start_pos))
            new_offset = pos_map[closest_pos]
        
        adjusted.append(MessageEntityCustomEmoji(
            offset=new_offset,
            length=entity.length,
            document_id=entity.document_id
        ))
        logger.info(f"Emoji premium ajustado: de offset={start_pos} para offset={new_offset}, document_id={entity.document_id}")
    
    return adjusted if adjusted else None

def clean_formatting_markers(text):
    """Remove marcadores de formatação do texto mantendo o conteúdo."""
    if not text:
        return text
        
    # Remove marcadores de formatação
    clean_text = text
    
    # Para negrito
    while "**" in clean_text:
        clean_text = clean_text.replace("**", "", 2)  # Remove apenas 2 ocorrências por vez
        
    # Para itálico
    while "__" in clean_text:
        clean_text = clean_text.replace("__", "", 2)
        
    # Para tachado
    while "~~" in clean_text:
        clean_text = clean_text.replace("~~", "", 2)
        
    # Para itálico alternativo
    while "*" in clean_text:
        clean_text = clean_text.replace("*", "", 2)
        
    # Para itálico alternativo 2
    while "_" in clean_text:
        clean_text = clean_text.replace("_", "", 2)
        
    return clean_text


# Configuração dos handlers de mensagens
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

        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                logger.info(f"Mensagem ignorada: enviada pelo bot no destino {chat_id} via {redir_id}")
                return

        message = event.message
        logger.info(f"Processando mensagem de chat_id: {chat_id}, msg_id: {message.id}")

        grouped_id = getattr(message, "grouped_id", None)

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
                                    entities = (
                                        caption_msg.entities
                                        if hasattr(caption_msg, "entities")
                                        else None
                                    )
                                    logger.info(
                                        f"Enviando álbum para {dest_id} com legenda: '{caption}', Entidades: {entities}"
                                    )
                                    if entities:
                                        for entity in entities:
                                            logger.info(
                                                f"Entidade da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                    if has_premium_features(caption_msg) or (
                                        entities and not config.get("transformations", {}).get("text")
                                    ):
                                        clean_caption = clean_formatting_markers(message.text)
                                        adjusted_entities = await adjust_entities(
                                            caption, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    elif config.get("transformations", {}).get("text"):
                                        transformed_caption = await apply_text_transformations(
                                            caption_msg.text, config["transformations"]["text"]
                                        )
                                        clean_caption = clean_formatting_markers(message.text)
                                        adjusted_entities = await adjust_entities(
                                            caption_msg.text, clean_caption, entities
                                        )
                                        caption = clean_caption
                                        entities = adjusted_entities
                                        logger.info(
                                            f"Legenda transformada: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                        )
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    break

                            for album_msg, _ in album_messages:
                                if hasattr(album_msg.media, "photo") and config.get(
                                    "transformations", {}
                                ).get("watermark"):
                                    try:
                                        image_bytes = await client.download_media(
                                            album_msg.media, bytes
                                        )
                                        watermarked_image = await add_watermark_to_image(
                                            image_bytes, config["transformations"]["watermark"]
                                        )
                                        files.append(watermarked_image)
                                        logger.info(f"Marca d'água aplicada a imagem em álbum")
                                    except Exception as e:
                                        logger.error(f"Erro ao aplicar marca d'água: {e}")
                                        files.append(album_msg.media)
                                else:
                                    files.append(album_msg.media)

                            # Log antes do envio do álbum
                            logger.info(f"[ENVIO] Iniciando envio de álbum com {len(files)} mídia(s) para chat_id: {dest_id}")
                            
                            try:
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                    album=True,
                                )
                                
                                # Log detalhado após envio bem-sucedido
                                if isinstance(sent_messages, list):
                                    sent_ids = [msg.id for msg in sent_messages]
                                    logger.info(
                                        f"[SUCESSO] Álbum enviado para {dest_id} via {redir_id}. IDs das mensagens: {sent_ids}"
                                    )
                                else:
                                    logger.info(
                                        f"[SUCESSO] Álbum enviado para {dest_id} via {redir_id}. ID da mensagem: {sent_messages.id}"
                                    )
                                
                                logger.info(
                                    f"Álbum com {len(files)} mídia(s) e legenda enviado para {dest_id} via {redir_id} - Legenda enviada: '{caption}', Entidades: {entities}"
                                )
                            except Exception as e:
                                logger.error(f"[FALHA] Erro ao enviar álbum com legenda para {dest_id}: {e}")
                                
                                # Tentativa alternativa sem formatação
                                logger.info(f"[RETRY] Tentando enviar álbum sem formatação para {dest_id}")
                                sent_messages = await client.send_file(
                                    int(dest_id),
                                    file=files,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                    album=True,
                                )
                                
                                # Log após envio alternativo bem-sucedido
                                if isinstance(sent_messages, list):
                                    sent_ids = [msg.id for msg in sent_messages]
                                    logger.info(
                                        f"[SUCESSO_RETRY] Álbum enviado sem formatação para {dest_id}. IDs: {sent_ids}"
                                    )
                                else:
                                    logger.info(
                                        f"[SUCESSO_RETRY] Álbum enviado sem formatação para {dest_id}. ID: {sent_messages.id}"
                                    )
                                
                                logger.info(
                                    f"Álbum com {len(files)} mídia(s) enviado (sem legenda) para {dest_id} via {redir_id}"
                                )

                            for idx, (album_msg, _) in enumerate(album_messages):
                                redirected_messages[chat_id][album_msg.id] = redirected_messages[
                                    chat_id
                                ].get(album_msg.id, {})
                                if isinstance(sent_messages, list) and idx < len(sent_messages):
                                    redirected_messages[chat_id][album_msg.id][dest_id] = (
                                        sent_messages[idx].id
                                    )
                                    logger.info(f"[TRACKING] Mensagem original {album_msg.id} -> destino {dest_id}:{sent_messages[idx].id}")
                                else:
                                    redirected_messages[chat_id][album_msg.id][dest_id] = (
                                        sent_messages.id
                                    )
                                    logger.info(f"[TRACKING] Mensagem original {album_msg.id} -> destino {dest_id}:{sent_messages.id}")

                        except Exception as e:
                            logger.error(f"[ERRO_CRÍTICO] Erro ao processar álbum para {dest_id}: {e}")

                        if dest_id == config["destinations"][-1]:
                            del albums_pending[album_key]
                    continue

            for dest_id in config["destinations"]:
                try:
                    is_premium = has_premium_features(message)
                    entities = message.entities if hasattr(message, "entities") else None

                    if message.text and not message.media:
                        logger.info(f"Texto original: '{message.text}', Entidades: {entities}")
                        clean_text = clean_formatting_markers(message.text)
                        if is_premium or (entities and not config.get("transformations", {}).get("text")):
                            if entities:
                                for entity in entities:
                                    logger.info(f"Entidade: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}")
                                    if isinstance(entity, MessageEntityCustomEmoji):
                                        logger.info(f"Emoji premium com document_id: {entity.document_id}")
        
                            # Ajustar entidades para o texto limpo
                            adjusted_entities = await adjust_entities(message.text, clean_text, entities)
        
                            # Log detalhado das entidades ajustadas
                            if adjusted_entities:
                                for entity in adjusted_entities:
                                    logger.info(f"Entidade ajustada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}")
                                    if isinstance(entity, MessageEntityCustomEmoji):
                                        logger.info(f"Emoji premium ajustado com document_id: {entity.document_id}")
                            
                            # Log antes do envio
                            logger.info(f"[ENVIO] Enviando mensagem de texto com formatação para {dest_id}")
                            
                            try:
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    clean_text,
                                    formatting_entities=adjusted_entities if adjusted_entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                
                                # Log após envio bem-sucedido
                                logger.info(
                                    f"[SUCESSO] Mensagem enviada para {dest_id} com ID {sent_message.id}"
                                )
                                
                                logger.info(
                                    f"Mensagem premium ou formatada enviada para {dest_id} via {redir_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                )
                            except Exception as e:
                                logger.error(f"[FALHA] Erro ao enviar com entidades para {dest_id}: {e}")
                                
                                # Tentativa alternativa sem formatação
                                logger.info(f"[RETRY] Tentando enviar texto sem formatação para {dest_id}")
                                
                                sent_message = await client.send_message(
                                    int(dest_id),
                                    clean_text,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                
                                # Log após envio alternativo bem-sucedido
                                logger.info(
                                    f"[SUCESSO_RETRY] Mensagem enviada sem formatação para {dest_id}. ID: {sent_message.id}"
                                )
                                
                                logger.info(
                                    f"Texto simples enviado para {dest_id} via {redir_id} - Texto enviado: '{clean_text}' (sem entidades)"
                                )
                        else:
                            transformed_text = (
                                await apply_text_transformations(
                                    message.text, config.get("transformations", {}).get("text", {})
                                )
                                if config.get("transformations", {}).get("text")
                                else message.text
                            )
                            clean_text = clean_formatting_markers(message.text)
                            adjusted_entities = await adjust_entities(
                                message.text, clean_text, entities
                            )
                            logger.info(
                                f"Texto transformado: '{transformed_text}', Entidades ajustadas: {adjusted_entities}"
                            )
                            if adjusted_entities:
                                for entity in adjusted_entities:
                                    logger.info(
                                        f"Entidade ajustada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            
                            # Log antes do envio
                            logger.info(f"[ENVIO] Enviando mensagem de texto transformado para {dest_id}")
                            
                            sent_message = await client.send_message(
                                int(dest_id),
                                clean_text,
                                formatting_entities=adjusted_entities if adjusted_entities else None,
                                parse_mode=None,
                                reply_to=message.reply_to_msg_id
                                if config.get("process_reply", False)
                                else None,
                            )
                            
                            # Log após envio bem-sucedido
                            logger.info(
                                f"[SUCESSO] Mensagem de texto transformado enviada para {dest_id}. ID: {sent_message.id}"
                            )
                            
                            logger.info(
                                f"Texto enviado para {dest_id} via {redir_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                            )

                    elif message.media:
                        caption = None
                        entities = message.entities if hasattr(message, "entities") else None
                        if message.text:
                            logger.info(
                                f"Legenda original da mídia: '{message.text}', Entidades: {entities}"
                            )
                            clean_caption = clean_formatting_markers(message.text)
                            if is_premium or (
                                entities and not config.get("transformations", {}).get("text")
                            ):
                                if entities:
                                    for entity in entities:
                                        logger.info(
                                            f"Entidade da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_caption, entities
                                )
                                caption = clean_caption
                                entities = adjusted_entities
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                            else:
                                transformed_caption = (
                                    await apply_text_transformations(
                                        message.text,
                                        config.get("transformations", {}).get("text", {}),
                                    )
                                    if config.get("transformations", {}).get("text")
                                    else message.text
                                )
                                clean_caption = clean_formatting_markers(message.text)
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_caption, entities
                                )
                                caption = clean_caption
                                entities = adjusted_entities
                                logger.info(
                                    f"Legenda transformada: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"Entidade ajustada da legenda: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )

                        if hasattr(message.media, "photo") and config.get("transformations", {}).get(
                            "watermark"
                        ):
                            try:
                                # Log antes do download
                                logger.info(f"[DOWNLOAD] Baixando imagem para aplicação de marca d'água")
                                
                                image_bytes = await client.download_media(message.media, bytes)
                                
                                # Log após download
                                logger.info(f"[DOWNLOAD_SUCESSO] Imagem baixada com sucesso: {len(image_bytes)} bytes")
                                
                                watermarked_image = await add_watermark_to_image(
                                    image_bytes, config["transformations"]["watermark"]
                                )
                                
                                # Log antes do envio da imagem com marca d'água
                                logger.info(f"[ENVIO] Enviando imagem com marca d'água para {dest_id}")
                                
                                try:
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                        reply_to=message.reply_to_msg_id
                                        if config.get("process_reply", False)
                                        else None,
                                    )
                                    
                                    # Log após envio bem-sucedido
                                    logger.info(
                                        f"[SUCESSO] Imagem com marca d'água enviada para {dest_id}. ID: {sent_message.id}"
                                    )
                                    
                                    logger.info(
                                        f"Imagem com marca d'água e legenda enviada para {dest_id} via {redir_id}"
                                    )
                                except Exception as e:
                                    logger.error(f"[FALHA] Erro ao enviar imagem com legenda para {dest_id}: {e}")
                                    
                                    # Tentativa alternativa sem formatação
                                    logger.info(f"[RETRY] Tentando enviar imagem sem formatação para {dest_id}")
                                    
                                    sent_message = await client.send_file(
                                        int(dest_id),
                                        file=watermarked_image,
                                        caption=caption,
                                        parse_mode=None,
                                        reply_to=message.reply_to_msg_id
                                        if config.get("process_reply", False)
                                        else None,
                                    )
                                    
                                    # Log após envio alternativo bem-sucedido
                                    logger.info(
                                        f"[SUCESSO_RETRY] Imagem enviada sem formatação para {dest_id}. ID: {sent_message.id}"
                                    )
                                    
                                    logger.info(
                                        f"Imagem com marca d'água enviada (sem legenda formatada) para {dest_id} via {redir_id}"
                                    )
                            except Exception as e:
                                logger.error(f"[FALHA_WATERMARK] Erro ao aplicar marca d'água: {e}")
                                
                                # Log antes do envio da imagem original
                                logger.info(f"[ENVIO] Enviando imagem original (sem marca d'água) para {dest_id}")
                                
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                
                                # Log após envio bem-sucedido
                                logger.info(
                                    f"[SUCESSO] Imagem original enviada para {dest_id}. ID: {sent_message.id}"
                                )
                        else:
                            # Log antes do envio de mídia
                            logger.info(f"[ENVIO] Enviando mídia para {dest_id}")
                            
                            try:
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    formatting_entities=entities if entities else None,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                
                                # Log após envio bem-sucedido
                                logger.info(
                                    f"[SUCESSO] Mídia enviada para {dest_id}. ID: {sent_message.id}"
                                )
                            except Exception as e:
                                logger.error(f"[FALHA] Erro ao enviar mídia com legenda para {dest_id}: {e}")
                                
                                # Tentativa alternativa sem formatação
                                logger.info(f"[RETRY] Tentando enviar mídia sem formatação para {dest_id}")
                                
                                sent_message = await client.send_file(
                                    int(dest_id),
                                    file=message.media,
                                    caption=caption,
                                    parse_mode=None,
                                    reply_to=message.reply_to_msg_id
                                    if config.get("process_reply", False)
                                    else None,
                                )
                                
                                # Log após envio alternativo bem-sucedido
                                logger.info(
                                    f"[SUCESSO_RETRY] Mídia enviada sem formatação para {dest_id}. ID: {sent_message.id}"
                                )

                        if hasattr(message.media, "photo"):
                            logger.info(f"Foto enviada para {dest_id} via {redir_id}")
                        elif hasattr(message.media, "document"):
                            doc = message.media.document
                            if any(
                                attr.__class__.__name__ == "DocumentAttributeSticker"
                                for attr in doc.attributes
                            ):
                                logger.info(f"[TIPO_MIDIA] Sticker enviado para {dest_id} via {redir_id}")
                            elif any(
                                attr.__class__.__name__ == "DocumentAttributeVideo"
                                for attr in doc.attributes
                            ):
                                logger.info(f"[TIPO_MIDIA] Vídeo enviado para {dest_id} via {redir_id}")
                            elif any(
                                attr.__class__.__name__ == "DocumentAttributeAudio"
                                for attr in doc.attributes
                            ):
                                logger.info(f"[TIPO_MIDIA] Áudio enviado para {dest_id} via {redir_id}")
                            else:
                                logger.info(f"[TIPO_MIDIA] Documento enviado para {dest_id} via {redir_id}")
                        else:
                            logger.info(f"[TIPO_MIDIA] Mídia não identificada enviada para {dest_id} via {redir_id}")

                    # Registra o ID da mensagem redirecionada no dicionário de rastreamento
                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(
                        message.id, {}
                    )
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id
                    logger.info(f"[TRACKING] Registrando msg_id {message.id} do chat {chat_id} redirecionada para {dest_id} como {sent_message.id}")

                except Exception as e:
                    logger.error(f"[ERRO_CRÍTICO] Erro ao enviar mensagem para {dest_id}: {e}")

    @client.on(events.MessageDeleted)
    async def handle_deleted_message(event):
        logger.info(f"[DELETADO] Mensagem deletada detectada nos chats: {event.deleted_ids}")
        chat_id = str(event.chat_id)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            logger.info(f"[DELETADO] Nenhum redirecionamento para mensagens deletadas em {chat_id}")
            return

        deletions = []
        for msg_id in event.deleted_ids:
            if msg_id in redirected_messages.get(chat_id, {}):
                deletions.append((msg_id, redirected_messages[chat_id][msg_id].copy()))
                logger.info(f"[DELETADO] Mensagem {msg_id} em {chat_id} encontrada para propagação de exclusão")

        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue

            for msg_id, destinations in deletions:
                for dest_id, sent_msg_id in destinations.items():
                    try:
                        logger.info(f"[DELETADO] Tentando deletar mensagem {sent_msg_id} em {dest_id}")
                        await client.delete_messages(int(dest_id), [sent_msg_id])
                        logger.info(
                            f"[DELETADO_SUCESSO] Mensagem {sent_msg_id} deletada em {dest_id} devido à exclusão em {chat_id}"
                        )
                    except Exception as e:
                        logger.error(f"[DELETADO_ERRO] Erro ao deletar mensagem {sent_msg_id} em {dest_id}: {e}")
                if msg_id in redirected_messages.get(chat_id, {}):
                    del redirected_messages[chat_id][msg_id]
                    logger.info(f"[TRACKING] Removendo registro de msg_id {msg_id} do chat {chat_id}")

    @client.on(events.MessageEdited)
    async def handle_edited_message(event):
        logger.info(
            f"[EDITADO] Mensagem editada detectada no chat_id: {event.chat_id}, msg_id: {event.message.id}"
        )
        chat_id = str(event.chat_id)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            logger.info(f"[EDITADO] Nenhum redirecionamento para mensagens editadas em {chat_id}")
            return

        message = event.message
        grouped_id = getattr(message, "grouped_id", None)

        is_premium = has_premium_features(message)
        entities = message.entities if hasattr(message, "entities") else None

        for redir_id, config in redirections.items():
            if chat_id not in config["sources"]:
                continue

            if message.id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_msg_id in redirected_messages[chat_id][message.id].items():
                    try:
                        logger.info(f"[EDITADO] Processando edição da mensagem {message.id} para {dest_id} (msg destino: {sent_msg_id})")
                        
                        if grouped_id:
                            logger.info(f"[EDITADO] Mensagem {message.id} pertence a um álbum (grouped_id: {grouped_id})")
                            album_messages = []
                            album_sent_ids = []
                            for src_msg_id, destinations in redirected_messages[chat_id].items():
                                if dest_id in destinations:
                                    try:
                                        src_msg = await client.get_messages(
                                            int(chat_id), ids=src_msg_id
                                        )
                                        if src_msg and getattr(src_msg, "grouped_id", None) == grouped_id:
                                            album_messages.append(src_msg)
                                            album_sent_ids.append(destinations[dest_id])
                                            logger.info(f"[EDITADO] Mensagem {src_msg_id} pertence ao mesmo álbum")
                                    except Exception as e:
                                        logger.error(
                                            f"[EDITADO_ERRO] Erro ao recuperar mensagem original {src_msg_id}: {e}"
                                        )

                            if album_messages:
                                files = []
                                caption = None
                                entities = None
                                if message.text:
                                    logger.info(
                                        f"[EDITADO] Legenda original do álbum editado: '{message.text}', Entidades: {entities}"
                                    )
                                    clean_text = clean_formatting_markers(message.text)
                                    if is_premium or (
                                        entities
                                        and not config.get("transformations", {}).get("text")
                                    ):
                                        if entities:
                                            for entity in entities:
                                                logger.info(
                                                    f"[EDITADO] Entidade da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                        adjusted_entities = await adjust_entities(
                                            message.text, clean_text, entities
                                        )
                                        caption = clean_text
                                        entities = adjusted_entities
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"[EDITADO] Entidade ajustada da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )
                                    else:
                                        transformed_caption = (
                                            await apply_text_transformations(
                                                message.text,
                                                config.get("transformations", {}).get("text", {}),
                                            )
                                            if config.get("transformations", {}).get("text")
                                            else message.text
                                        )
                                        clean_text = clean_formatting_markers(message.text)
                                        adjusted_entities = await adjust_entities(
                                            message.text, clean_text, entities
                                        )
                                        caption = clean_text
                                        entities = adjusted_entities
                                        logger.info(
                                            f"[EDITADO] Legenda transformada do álbum: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                        )
                                        if adjusted_entities:
                                            for entity in adjusted_entities:
                                                logger.info(
                                                    f"[EDITADO] Entidade ajustada da legenda do álbum editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                                )

                                for msg in album_messages:
                                    if hasattr(msg.media, "photo") and config.get(
                                        "transformations", {}
                                    ).get("watermark"):
                                        try:
                                            logger.info(f"[EDITADO_DOWNLOAD] Baixando imagem para aplicação de marca d'água")
                                            image_bytes = await client.download_media(
                                                msg.media, bytes
                                            )
                                            watermarked_image = await add_watermark_to_image(
                                                image_bytes, config["transformations"]["watermark"]
                                            )
                                            files.append(watermarked_image)
                                            logger.info(
                                                f"[EDITADO] Marca d'água aplicada a imagem em álbum editado"
                                            )
                                        except Exception as e:
                                            logger.error(
                                                f"[EDITADO_ERRO] Erro ao aplicar marca d'água em álbum editado: {e}"
                                            )
                                            files.append(msg.media)
                                    else:
                                        files.append(msg.media)

                                logger.info(f"[EDITADO_ENVIO] Reenviando álbum editado para {dest_id} com {len(files)} mídias")
                                
                                try:
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                        album=True,
                                    )
                                    
                                    # Log após reenvio bem-sucedido
                                    if isinstance(new_sent_messages, list):
                                        sent_ids = [msg.id for msg in new_sent_messages]
                                        logger.info(
                                            f"[EDITADO_SUCESSO] Álbum reenviado para {dest_id}. IDs: {sent_ids}"
                                        )
                                    else:
                                        logger.info(
                                            f"[EDITADO_SUCESSO] Álbum reenviado para {dest_id}. ID: {new_sent_messages.id}"
                                        )
                                    
                                except Exception as e:
                                    logger.error(f"[EDITADO_FALHA] Erro ao reenviar álbum editado: {e}")
                                    
                                    # Tentativa alternativa sem formatação
                                    logger.info(f"[EDITADO_RETRY] Tentando reenviar álbum sem formatação")
                                    
                                    new_sent_messages = await client.send_file(
                                        int(dest_id),
                                        file=files,
                                        caption=caption,
                                        parse_mode=None,
                                        album=True,
                                    )
                                    
                                    # Log após reenvio alternativo bem-sucedido
                                    if isinstance(new_sent_messages, list):
                                        sent_ids = [msg.id for msg in new_sent_messages]
                                        logger.info(
                                            f"[EDITADO_SUCESSO_RETRY] Álbum reenviado sem formatação para {dest_id}. IDs: {sent_ids}"
                                        )
                                    else:
                                        logger.info(
                                            f"[EDITADO_SUCESSO_RETRY] Álbum reenviado sem formatação para {dest_id}. ID: {new_sent_messages.id}"
                                        )

                                logger.info(f"[EDITADO_DELETE] Deletando mensagens antigas do álbum: {album_sent_ids}")
                                await client.delete_messages(int(dest_id), album_sent_ids)
                                
                                for idx, src_msg in enumerate(album_messages):
                                    if isinstance(new_sent_messages, list) and idx < len(
                                        new_sent_messages
                                    ):
                                        redirected_messages[chat_id][src_msg.id][dest_id] = (
                                            new_sent_messages[idx].id
                                        )
                                        logger.info(f"[EDITADO_TRACKING] Atualizando rastreamento: {src_msg.id} -> {dest_id}:{new_sent_messages[idx].id}")
                                    else:
                                        redirected_messages[chat_id][src_msg.id][dest_id] = (
                                            new_sent_messages.id
                                        )
                                        logger.info(f"[EDITADO_TRACKING] Atualizando rastreamento: {src_msg.id} -> {dest_id}:{new_sent_messages.id}")

                                logger.info(f"[EDITADO] Álbum editado reenviado para {dest_id} via {redir_id}")
                                continue

                        if message.text and not message.media:
                            logger.info(
                                f"[EDITADO] Texto original editado: '{message.text}', Entidades: {entities}"
                            )
                            clean_text = clean_formatting_markers(message.text)
                            if is_premium or (
                                entities and not config.get("transformations", {}).get("text")
                            ):
                                if entities:
                                    for entity in entities:
                                        logger.info(
                                            f"[EDITADO] Entidade do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_text, entities
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"[EDITADO] Entidade ajustada do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                
                                logger.info(f"[EDITADO_DELETE] Deletando mensagem antiga {sent_msg_id} em {dest_id}")
                                await client.delete_messages(int(dest_id), [sent_msg_id])
                                
                                logger.info(f"[EDITADO_ENVIO] Enviando nova mensagem com texto formatado para {dest_id}")
                                try:
                                    new_sent_message = await client.send_message(
                                        int(dest_id),
                                        clean_text,
                                        formatting_entities=adjusted_entities
                                        if adjusted_entities
                                        else None,
                                        parse_mode=None,
                                        reply_to=None,
                                    )
                                    
                                    # Log após envio bem-sucedido
                                    logger.info(
                                        f"[EDITADO_SUCESSO] Nova mensagem enviada para {dest_id}. ID: {new_sent_message.id}"
                                    )
                                    
                                    redirected_messages[chat_id][message.id][dest_id] = (
                                        new_sent_message.id
                                    )
                                    logger.info(f"[EDITADO_TRACKING] Atualizando rastreamento: {message.id} -> {dest_id}:{new_sent_message.id}")
                                    
                                    logger.info(
                                        f"[EDITADO] Mensagem premium ou formatada recriada em {dest_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                    )
                                except Exception as e:
                                    logger.error(f"[EDITADO_FALHA] Erro ao recriar mensagem com entidades: {e}")
                                    
                                    # Tentativa alternativa sem formatação
                                    logger.info(f"[EDITADO_RETRY] Tentando enviar texto editado sem formatação")
                                    
                                    new_sent_message = await client.send_message(
                                        int(dest_id),
                                        clean_text,
                                        parse_mode=None,
                                        reply_to=None,
                                    )
                                    
                                    # Log após envio alternativo bem-sucedido
                                    logger.info(
                                        f"[EDITADO_SUCESSO_RETRY] Mensagem enviada sem formatação para {dest_id}. ID: {new_sent_message.id}"
                                    )
                                    
                                    redirected_messages[chat_id][message.id][dest_id] = (
                                        new_sent_message.id
                                    )
                                    logger.info(f"[EDITADO_TRACKING] Atualizando rastreamento: {message.id} -> {dest_id}:{new_sent_message.id}")
                                    
                                    logger.info(
                                        f"[EDITADO] Mensagem recriada como texto simples em {dest_id} - Texto enviado: '{clean_text}'"
                                    )
                            else:
                                transformed_text = (
                                    await apply_text_transformations(
                                        message.text,
                                        config.get("transformations", {}).get("text", {}),
                                    )
                                    if config.get("transformations", {}).get("text")
                                    else message.text
                                )
                                clean_text = clean_formatting_markers(message.text)
                                adjusted_entities = await adjust_entities(
                                    message.text, clean_text, entities
                                )
                                logger.info(
                                    f"[EDITADO] Texto transformado editado: '{transformed_text}', Entidades ajustadas: {adjusted_entities}"
                                )
                                if adjusted_entities:
                                    for entity in adjusted_entities:
                                        logger.info(
                                            f"[EDITADO] Entidade ajustada do texto editado: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                        )
                                
                                logger.info(f"[EDITADO_EDIT] Editando mensagem {sent_msg_id} em {dest_id}")
                                await client.edit_message(
                                    int(dest_id),
                                    sent_msg_id,
                                    clean_text,
                                    formatting_entities=adjusted_entities if adjusted_entities else None,
                                )
                                
                                # Log após edição bem-sucedida
                                logger.info(
                                    f"[EDITADO_SUCESSO] Mensagem {sent_msg_id} editada em {dest_id}"
                                )
                                
                                logger.info(
                                    f"[EDITADO] Mensagem {sent_msg_id} editada em {dest_id} - Texto enviado: '{clean_text}', Entidades: {adjusted_entities}"
                                )

                        elif message.media:
                            caption = None
                            entities = message.entities if hasattr(message, "entities") else None
                            if message.text:
                                logger.info(
                                    f"[EDITADO] Legenda original da mídia editada: '{message.text}', Entidades: {entities}"
                                )
                                clean_text = clean_formatting_markers(message.text)
                                if is_premium or (
                                    entities and not config.get("transformations", {}).get("text")
                                ):
                                    if entities:
                                        for entity in entities:
                                            logger.info(
                                                f"[EDITADO] Entidade da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_text, entities
                                    )
                                    caption = clean_text
                                    entities = adjusted_entities
                                    if adjusted_entities:
                                        for entity in adjusted_entities:
                                            logger.info(
                                                f"[EDITADO] Entidade ajustada da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                else:
                                    transformed_caption = (
                                        await apply_text_transformations(
                                            message.text,
                                            config.get("transformations", {}).get("text", {}),
                                        )
                                        if config.get("transformations", {}).get("text")
                                        else message.text
                                    )
                                    clean_text = clean_formatting_markers(message.text)
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_text, entities
                                    )
                                    caption = clean_text
                                    entities = adjusted_entities
                                    logger.info(
                                        f"[EDITADO] Legenda transformada da mídia: '{transformed_caption}', Entidades ajustadas: {adjusted_entities}"
                                    )
                                    if adjusted_entities:
                                        for entity in adjusted_entities:
                                            logger.info(
                                                f"[EDITADO] Entidade ajustada da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )

                            if hasattr(message.media, "photo") and config.get(
                                "transformations", {}
                            ).get("watermark"):
                                try:
                                    logger.info(f"[EDITADO_DOWNLOAD] Baixando imagem editada para aplicação de marca d'água")
                                    image_bytes = await client.download_media(message.media, bytes)
                                    watermarked_image = await add_watermark_to_image(
                                        image_bytes, config["transformations"]["watermark"]
                                    )
                                    
                                    logger.info(f"[EDITADO_ENVIO] Enviando imagem editada com marca d'água para {dest_id}")
                                    try:
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            formatting_entities=entities if entities else None,
                                            parse_mode=None,
                                        )
                                        
                                        # Log após envio bem-sucedido
                                        logger.info(
                                            f"[EDITADO_SUCESSO] Imagem editada com marca d'água enviada para {dest_id}. ID: {new_sent_message.id}"
                                        )
                                        
                                        logger.info(
                                            f"[EDITADO] Imagem editada com marca d'água reenviada para {dest_id}"
                                        )
                                    except Exception as e:
                                        logger.error(f"[EDITADO_FALHA] Erro ao reenviar imagem editada com legenda: {e}")
                                        
                                        # Tentativa alternativa sem formatação
                                        logger.info(f"[EDITADO_RETRY] Tentando reenviar imagem editada sem formatação")
                                        
                                        new_sent_message = await client.send_file(
                                            int(dest_id),
                                            file=watermarked_image,
                                            caption=caption,
                                            parse_mode=None,
                                        )
                                        
                                        # Log após envio alternativo bem-sucedido
                                        logger.info(
                                            f"[EDITADO_SUCESSO_RETRY] Imagem editada enviada sem formatação para {dest_id}. ID: {new_sent_message.id}"
                                        )
                                        
                                        logger.info(
                                            f"[EDITADO] Imagem editada com marca d'água reenviada (sem legenda formatada) para {dest_id}"
                                        )
                                except Exception as e:
                                    logger.error(f"[EDITADO_FALHA_WATERMARK] Erro ao aplicar marca d'água em imagem editada: {e}")
                                    
                                    # Tentativa de envio da mídia original
                                    logger.info(f"[EDITADO_RETRY] Tentando reenviar a mídia original editada")
                                    
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                    )
                                    
                                    # Log após envio bem-sucedido
                                    logger.info(
                                        f"[EDITADO_SUCESSO_RETRY] Mídia original editada enviada para {dest_id}. ID: {new_sent_message.id}"
                                    )
                            else:
                                logger.info(f"[EDITADO_ENVIO] Enviando mídia editada para {dest_id}")
                                try:
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        formatting_entities=entities if entities else None,
                                        parse_mode=None,
                                    )
                                    
                                    # Log após envio bem-sucedido
                                    logger.info(
                                        f"[EDITADO_SUCESSO] Mídia editada enviada para {dest_id}. ID: {new_sent_message.id}"
                                    )
                                except Exception as e:
                                    logger.error(f"[EDITADO_FALHA] Erro ao reenviar mídia editada com legenda: {e}")
                                    
                                    # Tentativa alternativa sem formatação
                                    logger.info(f"[EDITADO_RETRY] Tentando reenviar mídia editada sem formatação")
                                    
                                    new_sent_message = await client.send_file(
                                        int(dest_id),
                                        file=message.media,
                                        caption=caption,
                                        parse_mode=None,
                                    )
                                    
                                    # Log após envio alternativo bem-sucedido
                                    logger.info(
                                        f"[EDITADO_SUCESSO_RETRY] Mídia editada enviada sem formatação para {dest_id}. ID: {new_sent_message.id}"
                                    )

                            logger.info(f"[EDITADO_DELETE] Deletando mensagem antiga {sent_msg_id} em {dest_id}")
                            await client.delete_messages(int(dest_id), [sent_msg_id])
                            
                            redirected_messages[chat_id][message.id][dest_id] = new_sent_message.id
                            logger.info(f"[EDITADO_TRACKING] Atualizando rastreamento: {message.id} -> {dest_id}:{new_sent_message.id}")
                            
                            logger.info(
                                f"[EDITADO] Mídia editada reenviada para {dest_id} como {new_sent_message.id} via {redir_id}"
                            )

                    except Exception as e:
                        logger.error(f"[EDITADO_ERRO_CRÍTICO] Erro ao editar mensagem {sent_msg_id} em {dest_id}: {e}")

    logger.info("Manipuladores de mensagens configurados com sucesso")