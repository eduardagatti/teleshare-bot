# TeleShare 📱🚀

**TeleShare** – O mais avançado sistema de repasse automático + agendamento de mensagens para Telegram (userbot baseado em Telethon).

Agora com **formatação 100% preservada** em todos os cenários:
- Links criados pelo menu do Telegram → chegam clicáveis
- Links no formato `[[Texto|url]]` → viram botões/links perfeitos
- Markdown literal `[texto](url)`, **negrito**, __itálico__, `código`, spoilers, etc. → tudo preservado
- Emojis premium (CustomEmoji) → funcionam perfeitamente
- Replacements, prefixo/sufixo, watermark em imagens → tudo com offset correto

O repasse agora é **exatamente igual** ao sistema de agendamento. Sem mais mensagens bugadas.

### Recursos Atuais (30/11/2025 – Versão Estável)

- Repasse automático de canais/grupos → múltiplos destinos
- Suporte completo a álbuns (mídias agrupadas)
- Filtros por tipo de mensagem (texto, foto, vídeo, sticker, forward, reply, etc.)
- Whitelist / Blacklist por palavras-chave
- Transformações de texto:
  - Substituições (`"velho" → "novo"`)
  - Prefixo + sufixo com placeholder `[[Message.Text]]`
  - Suporte total a markdown no prefixo/sufixo
- Watermark em imagens
- Agendamento de mensagens:
  - Envio único (once)
  - Diário (daily)
  - Suporte a múltiplos redirecionamentos
  - Mídias + texto + links `[[Texto|url]]`
- Deleção automática de mensagens repassadas (quando original é deletada)
- Edição automática (mensagens editadas são atualizadas nos destinos)
- Backup automático e manual de sessões + configurações
- Interface via bot (comandos privados)

### Requisitos

- Python 3.9+
- Telethon ≥ 1.36
- Pillow (para watermark)
- python-dateutil
- sqlite3 (incluso no Python)

### Instalação

```bash
git clone https://github.com/seu-usuario/TeleShare.git
cd TeleShare
pip install -r requirements.txt