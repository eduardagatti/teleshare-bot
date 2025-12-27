import json
import os
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

class Storage:
    def __init__(self, redirections_file, users_file):
        self.redirections_file = redirections_file
        self.users_file = users_file
        self.redirections = {}
        self.users = {}
        self.load_data()
    
    def load_data(self):
        """Carrega dados salvos de arquivos JSON"""
        try:
            if os.path.exists(self.redirections_file) and os.path.getsize(self.redirections_file) > 0:
                with open(self.redirections_file, 'r', encoding='utf-8') as f:
                    self.redirections = json.load(f)
            else:
                # Arquivo não existe ou está vazio, inicializa com dicionário vazio
                self.redirections = {}
                # Salva um JSON válido vazio no arquivo
                with open(self.redirections_file, 'w', encoding='utf-8') as f:
                    json.dump({}, f)
                
            if os.path.exists(self.users_file) and os.path.getsize(self.users_file) > 0:
                with open(self.users_file, 'r', encoding='utf-8') as f:
                    self.users = json.load(f)
            else:
                # Arquivo não existe ou está vazio, inicializa com dicionário vazio
                self.users = {}
                # Salva um JSON válido vazio no arquivo
                with open(self.users_file, 'w', encoding='utf-8') as f:
                    json.dump({}, f)
                
            logger.info("Dados carregados com sucesso")
        except Exception as e:
            logger.error(f"Erro ao carregar dados: {e}")
            # Inicializa com dicionários vazios mesmo em caso de erro
            self.redirections = {}
            self.users = {}
    
    def save_data(self):
        """Salva dados em arquivos JSON"""
        try:
            with open(self.redirections_file, 'w', encoding='utf-8') as f:
                json.dump(self.redirections, f, ensure_ascii=False, indent=4)
            with open(self.users_file, 'w', encoding='utf-8') as f:
                json.dump(self.users, f, ensure_ascii=False, indent=4)
            logger.info("Dados salvos com sucesso")
        except Exception as e:
            logger.error(f"Erro ao salvar dados: {e}")
    
    def add_redirection(self, phone_number, redirection_id, source_ids, destination_ids):
        """Adiciona nova configuração de redirecionamento"""
        if phone_number not in self.redirections:
            self.redirections[phone_number] = {}
    
        # Converter para strings para garantir consistência
        source_ids = [str(id) for id in source_ids]
        destination_ids = [str(id) for id in destination_ids]
    
        self.redirections[phone_number][redirection_id] = {
            "sources": source_ids,
            "destinations": destination_ids,
            "filters": {
                "text": False,
                "photo": False,
                "video": False,
                "audio": False,
                "document": False,
                "sticker": False,
                "animation": False,
                "voice": False,
                "forward": False,
                "reply": False
            },
            "transformations": {},
            "active": True,
            "created_at": datetime.now().isoformat()
        }
        self.save_data()
    
        # Solicitar backup imediato dos redirecionamentos
        try:
            from session_storage import SessionStorage
            ss = SessionStorage()
            ss.backup_redirections(self.redirections)
            logger.info(f"Backup de redirecionamentos criado após adicionar '{redirection_id}'")
        except Exception as e:
            logger.error(f"Erro ao criar backup após adicionar redirecionamento: {e}")
    
        return True
    
    def update_redirection_channels(self, phone_number, redirection_id, source_ids, destination_ids):
        """Atualiza apenas as fontes e destinos de um redirecionamento existente, preservando configurações."""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            # Converter para strings para garantir consistência
            source_ids = [str(id) for id in source_ids]
            destination_ids = [str(id) for id in destination_ids]
            
            # Atualiza apenas os campos necessários
            self.redirections[phone_number][redirection_id]["sources"] = source_ids
            self.redirections[phone_number][redirection_id]["destinations"] = destination_ids
            
            self.save_data()
            
            # Opcional: Solicitar backup imediato se necessário (igual ao add)
            try:
                from session_storage import SessionStorage
                ss = SessionStorage()
                ss.backup_redirections(self.redirections)
            except Exception:
                pass # Ignora erro de backup no edit para não travar
                
            return True
        return False
    
    def remove_redirection(self, phone_number, redirection_id):
        """Remove uma configuração de redirecionamento"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            del self.redirections[phone_number][redirection_id]
            self.save_data()
            return True
        return False
    
    def update_redirection_filters(self, phone_number, redirection_id, filters):
        """Atualiza filtros de uma configuração de redirecionamento"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            self.redirections[phone_number][redirection_id]["filters"] = filters
            self.save_data()
            return True
        return False
    
    def get_redirections(self, phone_number=None):
        """Retorna todas as configurações de redirecionamento ou apenas de um número específico"""
        if phone_number:
            logger.info(f"Obtendo redirecionamentos para {phone_number}. Chaves disponíveis: {list(self.redirections.keys())}")
            return self.redirections.get(phone_number, {})
        logger.info(f"Obtendo todos os redirecionamentos. Chaves disponíveis: {list(self.redirections.keys())}")
        return self.redirections
    
    def get_redirection(self, phone_number, redirection_id):
        """Retorna uma configuração específica de redirecionamento"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            return self.redirections[phone_number][redirection_id]
        return None
    
    def set_redirection_active(self, phone_number, redirection_id, active):
        """Ativa ou desativa um redirecionamento"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            self.redirections[phone_number][redirection_id]["active"] = active
            self.save_data()
            return True
        return False
    
    def update_redirection_transformations(self, phone_number, redirection_id, transformations):
        """Atualiza transformações de um redirecionamento"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            self.redirections[phone_number][redirection_id]["transformations"] = transformations
            self.save_data()
            return True
        return False
    
    def add_whitelist(self, phone_number, redirection_id, words):
        """Adiciona palavras à whitelist"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            self.redirections[phone_number][redirection_id]["whitelist"] = words
            self.save_data()
            return True
        return False
    
    def add_blacklist(self, phone_number, redirection_id, words):
        """Adiciona palavras à blacklist"""
        if phone_number in self.redirections and redirection_id in self.redirections[phone_number]:
            self.redirections[phone_number][redirection_id]["blacklist"] = words
            self.save_data()
            return True
        return False