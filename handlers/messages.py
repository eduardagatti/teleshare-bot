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


async def adjust_entities(original_text, transformed_text, entities):
    """
    Ajusta as entidades após transformações no texto, preservando corretamente
    formatações e emojis premium.
    """
    if not entities or original_text == transformed_text:
        return entities

    # Identificar delimitadores de formatação no texto original
    delimiters = ["**", "__", "~~", "*", "_"]
    
    # Primeiro, vamos criar uma versão "limpa" do texto original sem os delimitadores
    # para estabelecer um mapeamento correto entre original e transformado
    clean_original = original_text
    for delimiter in delimiters:
        clean_original = clean_original.replace(delimiter, "")
    
    # Verificar se o texto transformado corresponde ao texto original sem delimitadores
    if clean_original != transformed_text:
        # Se não corresponder, pode haver outras transformações além da remoção de delimitadores
        # Neste caso, precisamos criar um mapa de correspondência mais complexo
        position_map = {}
        clean_pos = 0
        orig_pos = 0
        
        while orig_pos < len(original_text) and clean_pos < len(clean_original):
            # Verificar se estamos em um delimitador
            is_delimiter = False
            for delimiter in delimiters:
                if original_text[orig_pos:].startswith(delimiter):
                    orig_pos += len(delimiter)
                    is_delimiter = True
                    break
            
            if not is_delimiter:
                position_map[orig_pos] = clean_pos
                orig_pos += 1
                clean_pos += 1
        
        # Mapeamento entre o texto limpo e o texto transformado
        # Se forem idênticos, é uma correspondência 1:1
        clean_to_transformed = {}
        for i in range(len(clean_original)):
            if i < len(transformed_text):
                clean_to_transformed[i] = i
    else:
        # Se corresponder, o mapeamento é direto
        position_map = {}
        orig_pos = 0
        clean_pos = 0
        
        while orig_pos < len(original_text):
            # Verificar se estamos em um delimitador
            is_delimiter = False
            for delimiter in delimiters:
                if original_text[orig_pos:].startswith(delimiter):
                    orig_pos += len(delimiter)
                    is_delimiter = True
                    break
            
            if not is_delimiter:
                position_map[orig_pos] = clean_pos
                orig_pos += 1
                clean_pos += 1
    
    # Agora, ajustar cada entidade usando o mapa de posições
    adjusted = []
    
    for entity in entities:
        try:
            # Para emojis personalizados, preservamos o document_id e ajustamos posição
            if isinstance(entity, MessageEntityCustomEmoji):
                # Encontrar a posição mapeada mais próxima
                offset_keys = sorted([k for k in position_map.keys() if k <= entity.offset])
                if offset_keys:
                    new_offset = position_map[offset_keys[-1]]
                    # Ajustar para diferença entre posição mapeada e posição real
                    if offset_keys[-1] < entity.offset:
                        offset_diff = entity.offset - offset_keys[-1]
                        # Não podemos simplesmente adicionar, pois pode haver delimitadores
                        # Tentamos encontrar caracteres equivalentes
                        char_count = 0
                        temp_pos = offset_keys[-1]
                        while temp_pos < entity.offset and char_count < offset_diff:
                            is_delimiter_char = False
                            for delimiter in delimiters:
                                if original_text[temp_pos:].startswith(delimiter):
                                    temp_pos += len(delimiter)
                                    is_delimiter_char = True
                                    break
                            if not is_delimiter_char:
                                temp_pos += 1
                                char_count += 1
                        # Agora temos o número de caracteres não-delimitadores
                        new_offset += char_count
                    
                    adjusted.append(
                        MessageEntityCustomEmoji(
                            offset=new_offset,
                            length=entity.length,  # Emojis geralmente têm comprimento fixo
                            document_id=entity.document_id
                        )
                    )
            # Para outras entidades de formatação
            elif isinstance(entity, (MessageEntityBold, MessageEntityItalic, MessageEntityStrike)):
                start_keys = sorted([k for k in position_map.keys() if k <= entity.offset])
                end_keys = sorted([k for k in position_map.keys() if k <= entity.offset + entity.length])
                
                if start_keys and end_keys:
                    start_key = start_keys[-1]
                    end_key = end_keys[-1]
                    
                    # Encontrar o texto da entidade no original
                    entity_text = original_text[entity.offset:entity.offset + entity.length]
                    # Remover delimitadores
                    clean_entity_text = entity_text
                    for delimiter in delimiters:
                        clean_entity_text = clean_entity_text.replace(delimiter, "")
                    
                    # Calcular novo offset
                    new_offset = position_map[start_key]
                    if start_key < entity.offset:
                        char_count = 0
                        temp_pos = start_key
                        while temp_pos < entity.offset:
                            is_delimiter_char = False
                            for delimiter in delimiters:
                                if original_text[temp_pos:].startswith(delimiter):
                                    temp_pos += len(delimiter)
                                    is_delimiter_char = True
                                    break
                            if not is_delimiter_char:
                                temp_pos += 1
                                char_count += 1
                        new_offset += char_count
                    
                    # Usar o comprimento do texto limpo
                    new_length = len(clean_entity_text)
                    
                    # Criar a entidade ajustada
                    entity_class = entity.__class__
                    adjusted.append(entity_class(offset=new_offset, length=new_length))
            else:
                # Para outras entidades, usar a abordagem padrão
                start_keys = sorted([k for k in position_map.keys() if k <= entity.offset])
                if start_keys:
                    start_key = start_keys[-1]
                    new_offset = position_map[start_key]
                    if start_key < entity.offset:
                        char_count = 0
                        temp_pos = start_key
                        while temp_pos < entity.offset:
                            is_delimiter_char = False
                            for delimiter in delimiters:
                                if original_text[temp_pos:].startswith(delimiter):
                                    temp_pos += len(delimiter)
                                    is_delimiter_char = True
                                    break
                            if not is_delimiter_char:
                                temp_pos += 1
                                char_count += 1
                        new_offset += char_count
                    
                    # Para outras entidades, usamos o comprimento original ajustado
                    entity_text = original_text[entity.offset:entity.offset + entity.length]
                    clean_entity_text = entity_text
                    for delimiter in delimiters:
                        clean_entity_text = clean_entity_text.replace(delimiter, "")
                    new_length = len(clean_entity_text)
                    
                    adjusted.append(entity.__class__(offset=new_offset, length=new_length))
        except Exception as e:
            logger.error(f"Erro ao ajustar entidade {entity.__class__.__name__}: {e}")
    
    return adjusted if adjusted else None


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
                                        clean_caption = caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                        clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                        clean_text = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                        if is_premium or (
                            entities and not config.get("transformations", {}).get("text")
                        ):
                            if entities:
                                for entity in entities:
                                    logger.info(
                                        f"Entidade: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            adjusted_entities = await adjust_entities(
                                message.text, clean_text, entities
                            )
                            if adjusted_entities:
                                for entity in adjusted_entities:
                                    logger.info(
                                        f"Entidade ajustada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                    )
                            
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
                            clean_text = transformed_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                            clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                    clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                            message.text, clean_caption, entities
                                        )
                                        caption = clean_caption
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
                                        clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                        adjusted_entities = await adjust_entities(
                                            message.text, clean_caption, entities
                                        )
                                        caption = clean_caption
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
                            clean_text = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                clean_text = transformed_text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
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
                                clean_caption = message.text.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                if is_premium or (
                                    entities and not config.get("transformations", {}).get("text")
                                ):
                                    if entities:
                                        for entity in entities:
                                            logger.info(
                                                f"[EDITADO] Entidade da legenda da mídia editada: {entity.__class__.__name__}, offset={entity.offset}, length={entity.length}"
                                            )
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_caption, entities
                                    )
                                    caption = clean_caption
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
                                    clean_caption = transformed_caption.replace("**", "").replace("__", "").replace("~~", "").replace("*", "").replace("_", "")
                                    adjusted_entities = await adjust_entities(
                                        message.text, clean_caption, entities
                                    )
                                    caption = clean_caption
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