# fix_db.py
from session_storage import SessionStorage
import logging
import os

# Configuração de log para vermos o resultado
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def fix_database():
    print("🔧 Iniciando correção manual do banco de dados...")
    
    # Inicializa o storage (que lê a DATABASE_URL do ambiente)
    storage = SessionStorage()
    
    try:
        conn = storage.get_connection()
        cursor = conn.cursor()
        
        print("🛠️ Criando tabela 'bot_settings'...")
        
        # SQL Direto para garantir a criação
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS bot_settings (
                phone_number VARCHAR(20) PRIMARY KEY,
                settings JSONB DEFAULT '{}'::jsonb,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        
        conn.commit()
        conn.close()
        print("✅ SUCESSO: Tabela 'bot_settings' criada/verificada!")
        
    except Exception as e:
        print(f"❌ ERRO CRÍTICO: {e}")

if __name__ == "__main__":
    fix_database()