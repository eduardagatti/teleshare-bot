# handlers/messages.py
import logging
import asyncio
import copy
import re
from collections import defaultdict
from io import BytesIO

from telethon import events
from PIL import Image, ImageDraw, ImageFont

from utils.filters import should_filter_message, filter_by_keyword

# Importação das Entidades
from telethon.tl.types import (
    MessageEntityBold, MessageEntityItalic, MessageEntityStrike, 
    MessageEntityUnderline, MessageEntityCode, MessageEntityPre, 
    MessageEntityTextUrl, MessageEntityCustomEmoji, MessageEntityMention,
    MessageEntityUrl, MessageEntityEmail, MessageEntityBotCommand,
    MessageEntitySpoiler
)

logger = logging.getLogger(__name__)

redirected_messages = {}
albums_pending = defaultdict(list)


def has_premium_features(message):
    """Verifica se a mensagem tem emojis premium"""
    if hasattr(message, 'entities') and message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityCustomEmoji):
                return True
    return False

def len_utf16(text):
    """Contagem de caracteres compatível com Telegram (UTF-16)"""
    if not text:
        return 0
    return len(text.encode('utf-16-le')) // 2

def parse_markdown_manually(text):
    """
    Processa Markdown simples (Bold, Italic, Link) manualmente.
    Retorna o texto LIMPO (sem **) e as entidades correspondentes.
    """
    if not text:
        return "", []

    final_text = text
    entities = []

    # Lista de padrões (ordem importa: links primeiro)
    patterns = [
        # Link: [texto](url)
        (r'\[(.*?)\]\((.*?)\)', MessageEntityTextUrl),
        # Negrito: **texto**
        (r'\*\*(.*?)\*\*', MessageEntityBold),
        # Itálico: __texto__
        (r'__(.*?)__', MessageEntityItalic),
        # Code: `texto`
        (r'`(.*?)`', MessageEntityCode),
    ]

    # Processamos um padrão por vez para evitar conflitos de índices em uma única passada
    # Isso é menos eficiente mas mais seguro para garantir que a limpeza de um não afete o outro incorretamente
    # No entanto, para manter a lógica do teleshare.py e simplicidade, faremos a substituição acumulativa
    
    # IMPORTANTE: A lógica do teleshare.py itera sobre TODOS os matches de uma vez? 
    # Não, lá ele foca em botões. Aqui precisamos processar o texto todo.
    # A melhor abordagem para não se perder nos índices é processar o texto e reconstruí-lo.
    
    # Vamos usar a mesma estratégia reversa que funcionou no teleshare.py, mas iterando por tipo de entidade
    
    for pattern_re, EntityClass in patterns:
        matches = list(re.finditer(pattern_re, final_text))
        
        # Iteramos reverso para que a alteração do tamanho do texto à direita não afete os índices à esquerda
        for match in reversed(matches):
            start_py, end_py = match.span()
            
            if EntityClass == MessageEntityTextUrl:
                display_text = match.group(1)
                url = match.group(2)
                # Calcula tamanho do texto visível em UTF-16
                ent_len_utf16 = len_utf16(display_text)
                entity = MessageEntityTextUrl(0, ent_len_utf16, url)
            else:
                display_text = match.group(1)
                ent_len_utf16 = len_utf16(display_text)
                entity = EntityClass(0, ent_len_utf16)

            # Substitui o texto marcado pelo texto limpo
            final_text = final_text[:start_py] + display_text + final_text[end_py:]

            # Calcula a posição inicial em UTF-16 no texto JÁ MODIFICADO (parcialmente)
            # Como estamos indo do fim para o começo, o texto à esquerda (0 até start_py) ainda não foi alterado NESTE loop
            # mas pode ter sido alterado em loops anteriores de outros patterns?
            # Risco: Se tivermos `**bold** e __italic__`, processar bold muda o texto. 
            # Se processarmos italic depois, os índices de italic obtidos no 're.finditer' inicial (antes do loop) estariam errados?
            # SIM. Por isso, a cada substituição, precisamos re-escanear ou garantir que não haja sobreposição.
            # Mas re-escanear é complexo.
            
            # SOLUÇÃO ROBUSTA SIMPLIFICADA:
            # Assumimos que não há aninhamento complexo (ex: **bold [link](url)**) para este parser simples.
            # O offset precisa ser calculado com base no texto final_text ATUAL.
            
            start_utf16 = len_utf16(final_text[:start_py])
            entity.offset = start_utf16
            
            entities.append(entity)

    # Como processamos por tipos separadamente, o problema de índices inválidos ao alterar o texto persiste.
    # Ex: Texto original: "A **B** C __D__"
    # 1. Processa Bold: vira "A B C __D__". Entidade Bold criada ok.
    # 2. Processa Italic: O regex vai buscar em "A B C __D__" (texto já alterado)? 
    # Do jeito que fiz acima, o 're.finditer' roda no 'final_text' ATUAL a cada iteração do loop principal.
    # Isso resolve o problema! A cada tipo de entidade, o texto base é atualizado.
    
    return final_text, entities

async def apply_text_transformations(text, original_entities, transformations):
    if text is None:
        text = ""
        
    if not transformations:
        return text, original_entities

    result_text = text
    # Copia profunda
    result_entities = copy.deepcopy(original_entities) if original_entities else []

    # 1. Substituições Simples
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result_text = result_text.replace(old, new)

    # 2. Formato (Template)
    if "format" in transformations:
        template = transformations["format"]
        
        if "[[Message.Text]]" in template:
            parts = template.split("[[Message.Text]]")
            prefix_raw = parts[0]
            suffix_raw = parts[1] if len(parts) > 1 else ""

            # A. Parse Manual
            prefix_text, prefix_entities = parse_markdown_manually(prefix_raw)
            suffix_text, suffix_entities = parse_markdown_manually(suffix_raw)

            # B. Calcula Shift
            offset_shift = len_utf16(prefix_text)

            # C. Ajusta Originais
            shifted_original_entities = []
            for ent in result_entities:
                ent.offset += offset_shift
                shifted_original_entities.append(ent)
            
            # D. Ajusta Sufixo
            original_len_utf16 = len_utf16(result_text)
            suffix_start_offset = offset_shift + original_len_utf16
            
            shifted_suffix_entities = []
            for ent in suffix_entities:
                ent.offset += suffix_start_offset
                shifted_suffix_entities.append(ent)

            # E. Combina
            result_text = prefix_text + result_text + suffix_text
            result_entities = prefix_entities + shifted_original_entities + shifted_suffix_entities
            
        else:
            result_text, result_entities = parse_markdown_manually(template)

    return result_text, result_entities


async def add_watermark_to_image(image_data, watermark_text):
    try:
        image = Image.open(BytesIO(image_data))
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36)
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
        image.save(output, format='JPEG')
        output.name = 'photo.jpg'
        output.seek(0)
        return output
    except Exception as e:
        logger.error(f"Erro ao adicionar marca d'água: {e}")
        output = BytesIO(image_data)
        output.name = 'photo.jpg'
        output.seek(0)
        return output


async def setup_message_handlers(client, storage):
    logger.info("Configurando manipuladores de mensagens para o cliente")

    @client.on(events.NewMessage)
    async def handle_new_message(event):
        chat_id = str(event.chat_id)
        message = event.message
        grouped_id = getattr(message, 'grouped_id', None)

        me = await client.get_me()
        phone = me.phone

        redirections = storage.get_redirections(phone)
        if not redirections:
            return

        for redir_id, config in redirections.items():
            if chat_id in config["destinations"] and event.out:
                return

        for redir_id, config in redirections.items():
            if not config.get("active", True):
                continue
            if chat_id not in config["sources"]:
                continue
            if await should_filter_message(message, config["filters"]):
                continue
            if await filter_by_keyword(message, config.get("whitelist", []), config.get("blacklist", [])):
                continue

            if chat_id not in redirected_messages:
                redirected_messages[chat_id] = {}

            # ===================== ÁLBUNS =====================
            if grouped_id:
                album_key = f"{chat_id}_{grouped_id}_{redir_id}"
                albums_pending[album_key].append((message, config))

                await asyncio.sleep(0.7)
                if f"{album_key}_processed" in albums_pending:
                    continue
                albums_pending[f"{album_key}_processed"] = True
                album_messages = albums_pending[album_key]

                for dest_id in config["destinations"]:
                    try:
                        files = []
                        caption = None
                        caption_entities = None

                        for msg, _ in album_messages:
                            if msg.text:
                                trans_config = config.get("transformations", {}).get("text", {})
                                target_text, target_entities = await apply_text_transformations(
                                    msg.text, 
                                    msg.entities, 
                                    trans_config
                                )
                                caption = target_text
                                caption_entities = target_entities
                                break

                        for album_msg, _ in album_messages:
                            file = album_msg.media
                            if hasattr(album_msg.media, 'photo') and config.get("transformations", {}).get("watermark"):
                                img_bytes = await client.download_media(album_msg.media, bytes)
                                file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])
                            files.append(file)

                        sent = await client.send_file(
                            int(dest_id),
                            file=files,
                            caption=caption,
                            formatting_entities=caption_entities,
                            parse_mode=None,
                            album=True,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                        sent_list = sent if isinstance(sent, list) else [sent]
                        for idx, (orig_msg, _) in enumerate(album_messages):
                            redirected_messages[chat_id][orig_msg.id] = redirected_messages[chat_id].get(orig_msg.id, {})
                            if idx < len(sent_list):
                                redirected_messages[chat_id][orig_msg.id][dest_id] = sent_list[idx].id

                    except Exception as e:
                        logger.error(f"Erro ao enviar álbum para {dest_id}: {e}")

                if dest_id == config["destinations"][-1]:
                    del albums_pending[album_key]
                continue

            # ===================== MENSAGENS NORMAIS =====================
            for dest_id in config["destinations"]:
                try:
                    trans_config = config.get("transformations", {}).get("text", {})
                    target_text, target_entities = await apply_text_transformations(
                        message.text, 
                        message.entities, 
                        trans_config
                    )

                    file = message.media
                    if message.media and hasattr(message.media, 'photo') and config.get("transformations", {}).get("watermark"):
                        img_bytes = await client.download_media(message.media, bytes)
                        file = await add_watermark_to_image(img_bytes, config["transformations"]["watermark"])

                    if message.media:
                        sent_message = await client.send_file(
                            int(dest_id),
                            file=file,
                            caption=target_text if target_text else None,
                            formatting_entities=target_entities,
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )
                    else:
                        sent_message = await client.send_message(
                            int(dest_id),
                            target_text or "",
                            formatting_entities=target_entities,
                            parse_mode=None,
                            reply_to=message.reply_to_msg_id if config.get("process_reply", False) else None
                        )

                    redirected_messages[chat_id][message.id] = redirected_messages[chat_id].get(message.id, {})
                    redirected_messages[chat_id][message.id][dest_id] = sent_message.id

                except Exception as e:
                    logger.error(f"Erro ao enviar mensagem para {dest_id}: {e}")

    @client.on(events.MessageDeleted)
    async def handle_deleted_message(event):
        chat_id = str(event.chat_id)
        me = await client.get_me()
        phone = me.phone
        redirections = storage.get_redirections(phone)
        if not redirections or chat_id not in redirected_messages:
            return

        for msg_id in event.deleted_ids:
            if msg_id in redirected_messages.get(chat_id, {}):
                for dest_id, sent_id in redirected_messages[chat_id][msg_id].items():
                    try:
                        await client.delete_messages(int(dest_id), [sent_id])
                    except Exception as e:
                        logger.error(f"Erro ao deletar {sent_id} em {dest_id}: {e}")
                del redirected_messages[chat_id][msg_id]

    @client.on(events.MessageEdited)
    async def handle_edited_message(event):
        await handle_new_message(event)

    logger.info("Manipuladores de mensagens configurados com sucesso")