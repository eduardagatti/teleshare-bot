import os
import psycopg2
from urllib.parse import urlparse

# URL do seu banco de dados (que você mandou no exemplo)
# Se essa URL mudar no futuro, pegue a nova no comando: heroku config:get DATABASE_URL
DB_URL = "postgres://u144tvjabmmpk1:p78e2a6298a5f419ed171947fdbdb70e5c10bd29f6d15767bf91ff5856546632d@c6sfjnr30ch74e.cluster-czrs8kj4isg7.us-east-1.rds.amazonaws.com:5432/d7ge590arsdh5t"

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