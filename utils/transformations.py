import re
from PIL import Image, ImageDraw, ImageFont
from io import BytesIO
import os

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
                print(f"Erro em regex {pattern}: {e}")
    
    # Formato personalizado (adicionar prefixo/sufixo)
    if "format" in transformations:
        format_template = transformations["format"]
        # Substitui placeholders por valores reais
        result = format_template.replace("[[Message.Text]]", result)
    
    return result

async def add_watermark_to_image(image_data, watermark_text):
    """Adiciona marca d'água a uma imagem"""
    try:
        image = Image.open(BytesIO(image_data))
        
        # Criar objeto de desenho
        draw = ImageDraw.Draw(image)
        
        # Definir fonte (usando uma fonte padrão)
        try:
            # Tenta usar Arial, comum em sistemas Windows
            font = ImageFont.truetype("arial.ttf", 36)
        except IOError:
            try:
                # Tenta usar uma fonte comum em sistemas Linux
                font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 36)
            except IOError:
                # Fallback para fonte padrão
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
        
        # Converter para BytesIO e dar um nome ao arquivo
        output = BytesIO()
        image.save(output, format='JPEG')
        output.name = 'photo.jpg'  # Importante: dar um nome ao arquivo
        output.seek(0)
        
        # Retornar o objeto BytesIO, não os bytes brutos
        return output
    except Exception as e:
        print(f"Erro ao adicionar marca d'água: {e}")
        # Criar um BytesIO dos dados originais em caso de erro
        output = BytesIO(image_data)
        output.name = 'photo.jpg'
        output.seek(0)
        return output