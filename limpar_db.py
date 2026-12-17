import os
import psycopg2
from urllib.parse import urlparse

# A URL vem da variável de ambiente: nunca escreva a senha do banco no código.
DB_URL = os.environ["DATABASE_URL"]

def limpar_tudo():
    print("Iniciando limpeza completa do banco de dados...")
    
    try:
        url = urlparse(DB_URL)
        conn = psycopg2.connect(
            dbname=url.path[1:],
            user=url.username,
            password=url.password,
            host=url.hostname,
            port=url.port or 5432,
            sslmode='require'
        )
        cursor = conn.cursor()

        # 1. Limpar TODAS as sessões (remove todas as linhas da tabela)
        # A tabela telethon_sessions é onde ficam as chaves de login
        print("1. Removendo TODAS as sessões salvas (telethon_sessions)...")
        try:
            cursor.execute("TRUNCATE TABLE telethon_sessions;")
            print("   -> Sucesso! Todas as sessões foram apagadas.")
        except Exception as e:
            print(f"   -> Erro ao limpar sessões (talvez a tabela não exista): {e}")
            conn.rollback()

        # 2. Resetar agendamentos (Opcional, mas recomendado para evitar conflitos antigos)
        # A tabela scheduled_messages guarda os agendamentos
        print("2. Resetando tabela de mensagens agendadas (scheduled_messages)...")
        try:
            cursor.execute("DROP TABLE IF EXISTS scheduled_messages;")
            print("   -> Sucesso! Tabela de agendamentos apagada.")
        except Exception as e:
            print(f"   -> Erro ao apagar tabela de agendamentos: {e}")
            conn.rollback()

        conn.commit()
        conn.close()
        print("\n✅ LIMPEZA CONCLUÍDA! O banco está zerado.")
        print("Agora reinicie o Heroku e faça o /connect novamente.")

    except Exception as e:
        print(f"❌ Erro fatal na conexão com o banco: {e}")

if __name__ == "__main__":
    limpar_tudo()