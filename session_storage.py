import os
import json
import logging
import time
import psycopg2
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

class SessionStorage:
    def __init__(self, db_url=None, backup_file="data/sessions_backup.json"):
        self.backup_file = backup_file
        
        # Usar variável de ambiente do Heroku ou valor padrão
        self.db_url = db_url or os.environ.get('DATABASE_URL')
        
        if self.db_url:
            # Inicializar banco de dados
            self.init_db()
        else:
            logger.error("DATABASE_URL não encontrada. Configure a variável de ambiente.")
    
    def parse_db_url(self):
        """Parse a DATABASE_URL para obter os parâmetros de conexão"""
        url = urlparse(self.db_url)
        dbname = url.path[1:]  # Remover a barra inicial
        user = url.username
        password = url.password
        host = url.hostname
        port = url.port or 5432
        
        return {
            'database': dbname,
            'user': user,
            'password': password,
            'host': host,
            'port': port
        }
    
    def get_connection(self):
        """Obtém conexão com o banco de dados PostgreSQL"""
        # Converter postgres:// para postgresql:// se necessário
        if self.db_url.startswith('postgres://'):
            db_url = self.db_url.replace('postgres://', 'postgresql://', 1)
        else:
            db_url = self.db_url
            
        return psycopg2.connect(db_url, sslmode='require')
    
    def init_db(self):
        """Inicializa o banco de dados PostgreSQL"""
        try:
            max_retries = 5
            for attempt in range(max_retries):
                try:
                    conn = self.get_connection()
                    cursor = conn.cursor()
                    
                    # Tabela para sessões
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS telethon_sessions (
                        phone_number TEXT PRIMARY KEY,
                        session_data TEXT NOT NULL,
                        updated_at INTEGER NOT NULL
                    )
                    ''')
                    
                    # Tabela para redirecionamentos
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS redirections_backup (
                        id SERIAL PRIMARY KEY,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    ''')
                    
                    conn.commit()
                    conn.close()
                    
                    logger.info(f"Banco de dados PostgreSQL inicializado")
                    return True
                except Exception as inner_e:
                    logger.error(f"Tentativa {attempt+1}/{max_retries} falhou: {inner_e}")
                    if attempt < max_retries - 1:
                        # Esperar antes de tentar novamente
                        time.sleep(2)
            
            raise Exception(f"Falha após {max_retries} tentativas de conexão")
        except Exception as e:
            logger.error(f"Erro crítico ao inicializar banco de dados PostgreSQL: {e}")
            # Falhar de forma silenciosa para manter compatibilidade
            return False
    
    def save_session(self, phone_number, session_string):
        """Salva uma sessão no banco de dados PostgreSQL"""
        try:
            current_time = int(time.time())
            
            conn = self.get_connection()
            cursor = conn.cursor()
            
            # Verificar se a sessão já existe
            cursor.execute("SELECT 1 FROM telethon_sessions WHERE phone_number = %s", (phone_number,))
            if cursor.fetchone():
                # Atualizar sessão existente
                cursor.execute("UPDATE telethon_sessions SET session_data = %s, updated_at = %s WHERE phone_number = %s", 
                              (session_string, current_time, phone_number))
            else:
                # Criar nova sessão
                cursor.execute("INSERT INTO telethon_sessions (phone_number, session_data, updated_at) VALUES (%s, %s, %s)", 
                              (phone_number, session_string, current_time))
            
            conn.commit()
            conn.close()
            
            logger.info(f"Sessão salva com sucesso para {phone_number}")
            return True
        except Exception as e:
            logger.error(f"Erro ao salvar sessão para {phone_number}: {e}")
            return False
    
    def get_session(self, phone_number):
        """Recupera uma sessão do banco de dados PostgreSQL"""
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT session_data FROM telethon_sessions WHERE phone_number = %s", (phone_number,))
            result = cursor.fetchone()
            conn.close()
            
            if result:
                logger.info(f"Sessão recuperada para {phone_number}")
                return result[0]  # StringSession diretamente
            logger.warning(f"Sessão não encontrada para {phone_number}")
            return None
        except Exception as e:
            logger.error(f"Erro ao recuperar sessão para {phone_number}: {e}")
            return None
    
    def delete_session(self, phone_number):
        """Remove uma sessão do banco de dados PostgreSQL"""
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM telethon_sessions WHERE phone_number = %s", (phone_number,))
            conn.commit()
            conn.close()
            
            logger.info(f"Sessão removida para {phone_number}")
            return True
        except Exception as e:
            logger.error(f"Erro ao remover sessão para {phone_number}: {e}")
            return False
    
    def create_backup(self):
        """Cria um backup de todas as sessões (não necessário com PostgreSQL, mas mantido para compatibilidade)"""
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT phone_number, session_data, updated_at FROM telethon_sessions")
            sessions = cursor.fetchall()
            conn.close()
            
            count = len(sessions)
            logger.info(f"Backup verificado com sucesso: {count} sessões no PostgreSQL")
            return True
        except Exception as e:
            logger.error(f"Erro ao verificar backup: {e}")
            return False
        
    def backup_redirections(self, redirections):
        """Cria um backup dos redirecionamentos no PostgreSQL"""
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            
            # Convertemos o dicionário para JSON
            json_data = json.dumps(redirections, ensure_ascii=False)
            
            # Verificar se já existe um registro
            cursor.execute("SELECT 1 FROM redirections_backup LIMIT 1")
            if cursor.fetchone():
                # Atualizar registro existente
                cursor.execute("UPDATE redirections_backup SET data = %s, updated_at = CURRENT_TIMESTAMP WHERE id = 1", 
                              (json_data,))
            else:
                # Criar novo registro
                cursor.execute("INSERT INTO redirections_backup (id, data) VALUES (1, %s)", (json_data,))
            
            conn.commit()
            conn.close()
            
            logger.info(f"Backup de redirecionamentos criado com sucesso no PostgreSQL")
            return True
        except Exception as e:
            logger.error(f"Erro ao criar backup de redirecionamentos: {e}")
            return False
    
    def restore_redirections(self):
        """Restaura redirecionamentos do PostgreSQL"""
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            
            cursor.execute("SELECT data FROM redirections_backup WHERE id = 1")
            result = cursor.fetchone()
            conn.close()
            
            if result:
                redirections = json.loads(result[0])
                logger.info(f"Redirecionamentos restaurados do PostgreSQL: {list(redirections.keys())}")
                return redirections
            
            logger.info(f"Nenhum backup de redirecionamentos encontrado no PostgreSQL")
            return None
        except Exception as e:
            logger.error(f"Erro ao restaurar redirecionamentos do PostgreSQL: {e}")
            return None
    
    def restore_from_backup(self):
        """Função mantida por compatibilidade - não usada com PostgreSQL"""
        logger.info("Usando PostgreSQL para persistência, sem necessidade de restauração de arquivo")
        return True