import sqlite3
import os
import json
import logging
import time

logger = logging.getLogger(__name__)

class SessionStorage:
    def __init__(self, db_path="data/sessions.db", backup_file="data/sessions_backup.json"):
        self.db_path = db_path
        self.backup_file = backup_file
        
        # Garantir que os diretórios existem
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        
        # Inicializar banco de dados
        self.init_db()
        
        # Restaurar do backup, se existir
        self.restore_from_backup()
    
    def init_db(self):
        """Inicializa o banco de dados SQLite"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS telethon_sessions (
                phone_number TEXT PRIMARY KEY,
                session_data TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            ''')
            conn.commit()
            conn.close()
            logger.info(f"Banco de dados SQLite inicializado em {self.db_path}")
        except Exception as e:
            logger.error(f"Erro ao inicializar banco de dados SQLite: {e}")
    
    def save_session(self, phone_number, session_string):
        """Salva uma sessão no banco de dados e no backup"""
        try:
            current_time = int(time.time())
            
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            # Verificar se a sessão já existe
            cursor.execute("SELECT 1 FROM telethon_sessions WHERE phone_number = ?", (phone_number,))
            if cursor.fetchone():
                # Atualizar sessão existente
                cursor.execute("UPDATE telethon_sessions SET session_data = ?, updated_at = ? WHERE phone_number = ?", 
                              (session_string, current_time, phone_number))
            else:
                # Criar nova sessão
                cursor.execute("INSERT INTO telethon_sessions (phone_number, session_data, updated_at) VALUES (?, ?, ?)", 
                              (phone_number, session_string, current_time))
            
            conn.commit()
            conn.close()
            
            # Criar backup
            self.create_backup()
            
            logger.info(f"Sessão salva com sucesso para {phone_number}")
            return True
        except Exception as e:
            logger.error(f"Erro ao salvar sessão para {phone_number}: {e}")
            return False
    
    def get_session(self, phone_number):
        """Recupera uma sessão do banco de dados"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute("SELECT session_data FROM telethon_sessions WHERE phone_number = ?", (phone_number,))
            result = cursor.fetchone()
            conn.close()
            
            if result:
                return result[0]  # StringSession diretamente
            return None
        except Exception as e:
            logger.error(f"Erro ao recuperar sessão para {phone_number}: {e}")
            return None
    
    def delete_session(self, phone_number):
        """Remove uma sessão do banco de dados e atualiza o backup"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute("DELETE FROM telethon_sessions WHERE phone_number = ?", (phone_number,))
            conn.commit()
            conn.close()
            
            # Atualizar backup
            self.create_backup()
            
            logger.info(f"Sessão removida para {phone_number}")
            return True
        except Exception as e:
            logger.error(f"Erro ao remover sessão para {phone_number}: {e}")
            return False
    
    def create_backup(self):
        """Cria um backup de todas as sessões em um arquivo JSON"""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute("SELECT phone_number, session_data, updated_at FROM telethon_sessions")
            sessions = cursor.fetchall()
            conn.close()
            
            backup_data = {}
            for phone, session, updated_at in sessions:
                backup_data[phone] = {
                    "session": session,
                    "updated_at": updated_at
                }
            
            with open(self.backup_file, 'w') as f:
                json.dump(backup_data, f)
            
            logger.info(f"Backup criado com sucesso: {len(sessions)} sessões")
            return True
        except Exception as e:
            logger.error(f"Erro ao criar backup: {e}")
            return False
        
    def backup_redirections(self, redirections):
        """Cria um backup dos redirecionamentos em um arquivo JSON separado"""
        # Usar diretório temporário do Heroku que persiste entre reinicializações
        backup_file = "/tmp/redirections_backup.json"
        try:
            with open(backup_file, 'w', encoding='utf-8') as f:
                json.dump(redirections, f, ensure_ascii=False, indent=4)
            logger.info(f"Backup de redirecionamentos criado com sucesso em {backup_file}")
            return True
        except Exception as e:
            logger.error(f"Erro ao criar backup de redirecionamentos: {e}")
            return False
    
    def restore_redirections(self):
        """Restaura redirecionamentos do arquivo de backup"""
        # Verificar primeiro no diretório temporário do Heroku
        backup_file = "/tmp/redirections_backup.json"
        if not os.path.exists(backup_file):
            backup_file = "data/redirections_backup.json"
            if not os.path.exists(backup_file):
                logger.info(f"Arquivo de backup de redirecionamentos não encontrado")
                return None
    
        try:
            with open(backup_file, 'r', encoding='utf-8') as f:
                redirections = json.load(f)
            logger.info(f"Redirecionamentos restaurados do backup: {list(redirections.keys())}")
            return redirections
        except Exception as e:
            logger.error(f"Erro ao restaurar redirecionamentos do backup: {e}")
            return None
    
    def restore_from_backup(self):
        """Restaura sessões do arquivo de backup"""
        if not os.path.exists(self.backup_file):
            logger.info("Arquivo de backup não encontrado. Nenhuma sessão para restaurar.")
            return False
        
        try:
            with open(self.backup_file, 'r') as f:
                backup_data = json.load(f)
            
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            restored_count = 0
            for phone, data in backup_data.items():
                session = data["session"]
                updated_at = data["updated_at"]
                
                # Verificar se já existe no banco
                cursor.execute("SELECT updated_at FROM telethon_sessions WHERE phone_number = ?", (phone,))
                result = cursor.fetchone()
                
                if not result or result[0] < updated_at:
                    # Backup mais recente, atualizar
                    if result:
                        cursor.execute("UPDATE telethon_sessions SET session_data = ?, updated_at = ? WHERE phone_number = ?", 
                                      (session, updated_at, phone))
                    else:
                        cursor.execute("INSERT INTO telethon_sessions (phone_number, session_data, updated_at) VALUES (?, ?, ?)", 
                                      (phone, session, updated_at))
                    restored_count += 1
            
            conn.commit()
            conn.close()
            
            logger.info(f"Restauradas {restored_count} sessões do backup")
            return True
        except Exception as e:
            logger.error(f"Erro ao restaurar sessões do backup: {e}")
            return False