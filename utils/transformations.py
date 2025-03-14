# utils/transformations.py
import re
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
import os
import logging

logger = logging.getLogger(__name__)

async def apply_text_transformations(text, transformations):
    """Aplica transformações ao texto da mensagem"""
    if not text or not transformations:
        return text
    
    result = text
    
    # Substituições simples
    if "replacements" in transformations:
        for old, new in transformations["replacements"]:
            result = result.replace(old, new)
    
    # Substituições com regex
    if "regex_replacements" in transformations:
        for pattern, repl in transformations["regex_replacements"]:
            try:
                result = re.sub(pattern, repl, result)
            except Exception as e:
                logger.error(f"Erro em regex {pattern}: {e}")
    
    # Formato personalizado (adicionar prefixo/sufixo)
    if "format" in transformations:
        format_template = transformations["format"]
        # Substitui placeholders por valores reais
        result = format_template.replace("[[Message.Text]]", result)
    
    return result

def apply_image_transformations(image_path, watermark_text):
    """Aplica uma marca d'água a uma imagem e retorna o caminho do arquivo modificado"""
    if not watermark_text:
        return image_path
    
    try:
        # Abrir a imagem a partir do caminho
        image = Image.open(image_path)
        
        # Criar objeto de desenho
        draw = ImageDraw.Draw(image)
        
        # Definir fonte (usando uma fonte padrão)
        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36)
            except IOError:
                font = ImageFont.load_default()
        
        # Calcular dimensões
        width, height = image.size
        
        # Para versões mais novas do Pillow
        try:
            text_bbox = draw.textbbox((0, 0), watermark_text, font=font)
            text_width = text_bbox[2] - text_bbox[0]
            text_height = text_bbox[3] - text_bbox[1]
        except AttributeError:
            # Para versões mais antigas do Pillow
            text_width, text_height = draw.textsize(watermark_text, font=font)
        
        x = (width - text_width) / 2
        y = height - text_height - 10
        
        # Adicionar sombra para melhor legibilidade
        draw.text((x+2, y+2), watermark_text, font=font, fill=(0, 0, 0, 128))
        draw.text((x, y), watermark_text, font=font, fill=(255, 255, 255, 200))
        
        # Salvar a imagem modificada no mesmo caminho
        image.save(image_path, format='JPEG')
        
        return image_path
    
    except Exception as e:
        logger.error(f"Erro ao adicionar marca d'água: {e}")
        return image_path