# session_storage.py
import os
import json
import logging
import time as time_module
import psycopg2
from urllib.parse import urlparse
from datetime import datetime, timezone, time

logger = logging.getLogger(__name__)

class SessionStorage:
    def __init__(self, db_url=None, backup_file="data/sessions_backup.json"):
        self.backup_file = backup_file
        self.db_url = db_url or os.environ.get('DATABASE_URL')
        if self.db_url:
            self.init_db()
        else:
            logger.error("DATABASE_URL não encontrada. Configure a variável de ambiente.")

    def parse_db_url(self):
        url = urlparse(self.db_url)
        dbname = url.path[1:]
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
        db_params = self.parse_db_url()
        return psycopg2.connect(
            dbname=db_params['database'],
            user=db_params['user'],
            password=db_params['password'],
            host=db_params['host'],
            port=db_params['port'],
            sslmode=os.environ.get('DB_SSLMODE', 'require')
        )

    def init_db(self):
        """Cria as tabelas necessárias se não existirem."""
        try:
            max_retries = 5
            for attempt in range(max_retries):
                try:
                    conn = self.get_connection()
                    cursor = conn.cursor()
                    
                    # Tabela de sessões (Telethon)
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS telethon_sessions (
                        phone_number TEXT PRIMARY KEY,
                        session_data TEXT NOT NULL,
                        updated_at INTEGER NOT NULL
                    )
                    ''')
                    
                    # Tabela de backup de redirecionamentos (JSON)
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS redirections_backup (
                        id SERIAL PRIMARY KEY,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    ''')
                    
                    # Tabela de mensagens agendadas
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS scheduled_messages (
                        id SERIAL PRIMARY KEY,
                        phone_number TEXT NOT NULL,
                        redirection_ids TEXT[] NOT NULL,
                        message_data JSONB NOT NULL,
                        schedule_type TEXT NOT NULL,
                        schedule_time TIMESTAMP,
                        daily_time INTEGER,
                        last_sent TIMESTAMP,
                        active BOOLEAN DEFAULT TRUE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    ''')

                    # --- NOVA TABELA DE CONFIGURAÇÕES (ADICIONADO AQUI) ---
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS bot_settings (
                        phone_number VARCHAR(20) PRIMARY KEY,
                        settings JSONB DEFAULT '{}'::jsonb,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    ''')
                    # -----------------------------------------------------

                    conn.commit()
                    conn.close()
                    logger.info("Banco de dados PostgreSQL inicializado com todas as tabelas.")
                    return True
                except Exception as inner_e:
                    logger.error(f"Tentativa {attempt+1}/{max_retries} falhou: {inner_e}")
                    if attempt < max_retries - 1:
                        time_module.sleep(2)
            raise Exception(f"Falha após {max_retries} tentativas de conexão")
        except Exception as e:
            logger.error(f"Erro crítico ao inicializar banco de dados PostgreSQL: {e}")
            return False

    def save_session(self, phone_number, session_string):
        try:
            current_time = int(time_module.time())
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM telethon_sessions WHERE phone_number = %s", (phone_number,))
            if cursor.fetchone():
                cursor.execute("UPDATE telethon_sessions SET session_data = %s, updated_at = %s WHERE phone_number = %s",
                               (session_string, current_time, phone_number))
            else:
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
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT session_data FROM telethon_sessions WHERE phone_number = %s", (phone_number,))
            result = cursor.fetchone()
            conn.close()
            if result:
                logger.info(f"Sessão recuperada para {phone_number}")
                return result[0]
            logger.warning(f"Sessão não encontrada para {phone_number}")
            return None
        except Exception as e:
            logger.error(f"Erro ao recuperar sessão para {phone_number}: {e}")
            return None

    def delete_session(self, phone_number):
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
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            json_data = json.dumps(redirections, ensure_ascii=False)
            cursor.execute("SELECT 1 FROM redirections_backup LIMIT 1")
            if cursor.fetchone():
                cursor.execute("UPDATE redirections_backup SET data = %s::jsonb, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
                               (json_data,))
            else:
                cursor.execute("INSERT INTO redirections_backup (id, data) VALUES (1, %s::jsonb)", (json_data,))
            conn.commit()
            conn.close()
            logger.info("Backup de redirecionamentos criado com sucesso no PostgreSQL")
            return True
        except Exception as e:
            logger.error(f"Erro ao criar backup de redirecionamentos: {e}")
            return False

    def restore_redirections(self):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT data FROM redirections_backup WHERE id = 1")
            result = cursor.fetchone()
            conn.close()
            if result:
                if isinstance(result[0], dict):
                    redirections = result[0]
                else:
                    redirections = json.loads(result[0])
                logger.info(f"Redirecionamentos restaurados do PostgreSQL: {list(redirections.keys())}")
                return redirections
            logger.info("Nenhum backup de redirecionamentos encontrado no PostgreSQL")
            return None
        except Exception as e:
            logger.error(f"Erro ao restaurar redirecionamentos do PostgreSQL: {e}")
            return None

    def save_scheduled_message(self, phone_number, redirection_ids, message_data, schedule_type, schedule_time=None, daily_time=None):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            json_data = json.dumps(message_data, ensure_ascii=False)
            daily_time_minutes = None
            if schedule_type == 'daily' and daily_time:
                if hasattr(daily_time, 'hour') and hasattr(daily_time, 'minute'):
                    daily_time_minutes = daily_time.hour * 60 + daily_time.minute
                    logger.debug(f"Convertendo daily_time {daily_time} para {daily_time_minutes} minutos")
                else:
                    logger.error(f"daily_time inválido para tipo 'daily': {daily_time}")
                    return None
            elif schedule_type == 'once':
                if schedule_time:
                    if schedule_time.tzinfo is None:
                        schedule_time = schedule_time.replace(tzinfo=timezone.utc)
                    logger.debug(f"Salvando mensagem 'once' com schedule_time: {schedule_time} (UTC)")
                else:
                    logger.error(f"schedule_time não fornecido para mensagem 'once' de {phone_number}")
                    return None
            cursor.execute(
                """
                INSERT INTO scheduled_messages (phone_number, redirection_ids, message_data, schedule_type, schedule_time, daily_time)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (phone_number, redirection_ids, json_data, schedule_type, schedule_time, daily_time_minutes)
            )
            scheduled_id = cursor.fetchone()[0]
            conn.commit()
            conn.close()
            logger.info(f"Mensagem agendada salva com ID {scheduled_id} para {phone_number}")
            return scheduled_id
        except Exception as e:
            logger.error(f"Erro ao salvar mensagem agendada para {phone_number}: {e}")
            return None

    def get_scheduled_messages(self, phone_number=None, active_only=True):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            
            query = """
                SELECT id, phone_number, redirection_ids, message_data, schedule_type, schedule_time, daily_time, active, last_sent
                FROM scheduled_messages
            """
            conditions = []
            params = []

            if phone_number:
                conditions.append("phone_number = %s")
                params.append(phone_number)
            
            if active_only:
                conditions.append("active = TRUE")
            
            if conditions:
                query += " WHERE " + " AND ".join(conditions)
            
            query += " ORDER BY id ASC"

            cursor.execute(query, tuple(params))
            results = cursor.fetchall()
            conn.close()
            
            scheduled = []
            for row in results:
                daily_time = row[6]
                schedule_time = row[5]
                converted_daily_time = None
                if daily_time is not None and row[4] == 'daily':
                    try:
                        if isinstance(daily_time, int):
                            total_minutes = daily_time
                            if 0 <= total_minutes <= 1439:
                                hours = total_minutes // 60
                                minutes = total_minutes % 60
                                converted_daily_time = time(hour=hours, minute=minutes)
                    except Exception as e:
                        logger.error(f"Erro ao converter daily_time: {e}")
                        continue
                        
                scheduled.append({
                    "id": row[0],
                    "phone_number": row[1],
                    "redirection_ids": row[2],
                    "message_data": row[3] if isinstance(row[3], dict) else json.loads(row[3]),
                    "schedule_type": row[4],
                    "schedule_time": schedule_time,
                    "daily_time": converted_daily_time,
                    "active": row[7],
                    "last_sent": row[8]
                })
            return scheduled
        except Exception as e:
            logger.error(f"Erro ao recuperar mensagens agendadas: {e}")
            return []

    def update_scheduled_message_data(self, scheduled_id, new_message_data):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            json_data = json.dumps(new_message_data, ensure_ascii=False)
            cursor.execute(
                "UPDATE scheduled_messages SET message_data = %s WHERE id = %s",
                (json_data, scheduled_id)
            )
            conn.commit()
            conn.close()
            logger.info(f"Dados da mensagem agendada ID {scheduled_id} atualizados com sucesso (Link Swap).")
            return True
        except Exception as e:
            logger.error(f"Erro ao atualizar mensagem agendada ID {scheduled_id}: {e}")
            return False
            
    def update_scheduled_message_schedule(self, scheduled_id, schedule_type, schedule_time=None, daily_time=None):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            daily_time_minutes = None
            if schedule_type == 'daily' and daily_time:
                daily_time_minutes = daily_time.hour * 60 + daily_time.minute
            cursor.execute(
                """
                UPDATE scheduled_messages 
                SET schedule_type = %s, schedule_time = %s, daily_time = %s 
                WHERE id = %s
                """,
                (schedule_type, schedule_time, daily_time_minutes, scheduled_id)
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Erro ao atualizar horário do agendamento ID {scheduled_id}: {e}")
            return False

    def set_scheduled_message_active(self, scheduled_id, active):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("UPDATE scheduled_messages SET active = %s WHERE id = %s", (active, scheduled_id))
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Erro ao atualizar status do agendamento {scheduled_id}: {e}")
            return False

    def set_scheduled_messages_active_by_redirection_id(self, phone_number, redirection_id, active):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE scheduled_messages SET active = %s WHERE phone_number = %s AND %s = ANY(redirection_ids)",
                (active, phone_number, redirection_id)
            )
            affected = cursor.rowcount
            conn.commit()
            conn.close()
            return affected
        except Exception as e:
            logger.error(f"Erro ao atualizar status em massa para {redirection_id}: {e}")
            return 0

    def delete_scheduled_message(self, scheduled_id):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM scheduled_messages WHERE id = %s", (scheduled_id,))
            conn.commit()
            conn.close()
            logger.info(f"Mensagem agendada ID {scheduled_id} excluída permanentemente")
            return True
        except Exception as e:
            logger.error(f"Erro ao excluir mensagem agendada ID {scheduled_id}: {e}")
            return False
        
    def update_last_sent(self, scheduled_id, sent_time_utc):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE scheduled_messages SET last_sent = %s WHERE id = %s",
                (sent_time_utc, scheduled_id)
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Erro ao atualizar last_sent para ID {scheduled_id}: {e}")
            return False

    def delete_scheduled_messages_by_redirection_id(self, phone_number, redirection_id):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM scheduled_messages WHERE phone_number = %s AND %s = ANY(redirection_ids)",
                (phone_number, redirection_id)
            )
            affected = cursor.rowcount
            conn.commit()
            conn.close()
            logger.info(f"Excluídos {affected} agendamentos vinculados ao sistema {redirection_id}")
            return True
        except Exception as e:
            logger.error(f"Erro ao excluir agendamentos por sistema: {e}")
            return False

    def delete_scheduled_messages_bulk(self, ids_list):
        try:
            if not ids_list: return True
            ids_list = [int(i) for i in ids_list]
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM scheduled_messages WHERE id = ANY(%s)",
                (ids_list,)
            )
            affected = cursor.rowcount
            conn.commit()
            conn.close()
            logger.info(f"Excluídos {affected} agendamentos em massa")
            return True
        except Exception as e:
            logger.error(f"Erro ao excluir agendamentos em massa: {e}")
            return False
        
    def delete_scheduled_messages_by_redirection_and_status(self, phone_number, redirection_id, active):
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM scheduled_messages WHERE phone_number = %s AND %s = ANY(redirection_ids) AND active = %s",
                (phone_number, redirection_id, active)
            )
            affected = cursor.rowcount
            conn.commit()
            conn.close()
            logger.info(f"Excluídos {affected} agendamentos ({'ativos' if active else 'pausados'}) do sistema {redirection_id}")
            return affected
        except Exception as e:
            logger.error(f"Erro ao excluir agendamentos por status: {e}")
            return 0
        
    # --- MÉTODOS DE CONFIGURAÇÃO (PREFERÊNCIAS) ---
    def get_bot_settings(self, phone):
        """Retorna as configurações do usuário ou padrões se não existirem."""
        default_settings = {
            "sched_sort": "time",   # time | newest | oldest | id
            "redir_sort": "newest"  # newest | oldest | alpha
        }
        try:
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT settings FROM bot_settings WHERE phone_number = %s", (phone,))
            row = cursor.fetchone()
            conn.close()
            if row:
                saved = row[0]
                # Mescla com default para garantir que chaves novas existam
                return {**default_settings, **saved}
            return default_settings
        except Exception as e:
            # logger.error(f"Erro ao ler configs: {e}")
            # Se a tabela não existir, retorna default silenciosamente para não poluir log até ser criada
            return default_settings

    def update_bot_setting(self, phone, key, value):
        """Atualiza uma configuração específica."""
        try:
            current = self.get_bot_settings(phone)
            current[key] = value
            
            conn = self.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO bot_settings (phone_number, settings, updated_at) VALUES (%s, %s, NOW()) ON CONFLICT (phone_number) DO UPDATE SET settings = EXCLUDED.settings, updated_at = NOW()",
                (phone, json.dumps(current))
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            logger.error(f"Erro ao salvar config: {e}")
            return False