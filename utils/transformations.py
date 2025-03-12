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

async def apply_text_transformations_with_entities(text, entities, transformations):
    """
    Aplica transformações ao texto enquanto preserva entidades especiais
    
    Parameters:
    text (str): Texto original da mensagem
    entities (list): Lista de entidades da mensagem
    transformations (dict): Configurações de transformação
    
    Returns:
    tuple: (texto transformado, entidades ajustadas)
    """
    # Se não há transformações ou entidades, retorna diretamente
    if not transformations or not entities:
        return text, entities
    
    # Primeiro aplicamos as transformações ao texto
    transformed_text = await apply_text_transformations(text, transformations)
    
    # Se o texto não foi modificado, retorna diretamente
    if text == transformed_text:
        return transformed_text, entities
    
    # Se apenas substituições simples foram aplicadas, tentamos ajustar as entidades
    if "replacements" in transformations and not "format" in transformations and not "regex_replacements" in transformations:
        try:
            # Criamos um mapa de deslocamento para cada caractere no texto original
            offset_map = []
            current_index = 0
            
            for i in range(len(text)):
                offset_map.append(current_index)
                current_index += 1
            
            # Adicionar o último índice
            offset_map.append(current_index)
            
            # Agora, para cada substituição, atualizamos o mapa de deslocamento
            for old, new in transformations["replacements"]:
                # Encontrar todas as ocorrências da string antiga
                start_index = 0
                while True:
                    start_index = text.find(old, start_index)
                    if start_index == -1:
                        break
                    
                    # Calcular o deslocamento para caracteres após esta substituição
                    len_diff = len(new) - len(old)
                    if len_diff != 0:
                        for i in range(start_index + len(old), len(text) + 1):
                            offset_map[i] += len_diff
                    
                    start_index += len(old)
            
            # Agora ajustamos as entidades usando o mapa de deslocamento
            adjusted_entities = []
            for entity in entities:
                # Clonar a entidade (assumindo que é um objeto com atributos)
                new_entity = type(entity).__new__(type(entity))
                for attr_name in dir(entity):
                    if not attr_name.startswith('_') and attr_name != 'to_dict':
                        try:
                            setattr(new_entity, attr_name, getattr(entity, attr_name))
                        except:
                            pass
                
                # Ajustar offset e comprimento
                if hasattr(new_entity, 'offset') and hasattr(new_entity, 'length'):
                    start_offset = offset_map[new_entity.offset]
                    end_offset = offset_map[min(new_entity.offset + new_entity.length, len(offset_map) - 1)]
                    new_entity.offset = start_offset
                    new_entity.length = end_offset - start_offset
                
                adjusted_entities.append(new_entity)
            
            return transformed_text, adjusted_entities
        except Exception as e:
            print(f"Erro ao ajustar entidades: {e}")
            # Em caso de erro, é mais seguro não usar entidades
            return transformed_text, None
    else:
        # Para transformações complexas, não tentamos ajustar as entidades
        return transformed_text, None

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