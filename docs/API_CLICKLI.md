# API que o clickli.pro precisa ter

O painel usa esta API para criar links e mudar o destino quando um link cai.
Se você usa uma IA ou um programador no clickli, mande o texto abaixo.

---

Crie uma API no clickli.pro com estas regras:

**Acesso.** Toda chamada traz o cabeçalho `Authorization: Bearer CHAVE`. A CHAVE fica em uma variável de ambiente do servidor (`API_KEY`), com pelo menos 32 caracteres aleatórios. Nunca coloque a chave no código da página. Compare em tempo constante. Sem chave ou com chave errada, responda 401 em JSON.

| Chamada | Corpo | Resposta |
| --- | --- | --- |
| `GET /api/v1/links` | | 200 `{"links":[{"slug":"vip","url":"https://..."}]}` |
| `GET /api/v1/links/{slug}` | | 200 `{"slug":"vip","url":"https://..."}` |
| `POST /api/v1/links` | `{"slug":"vip","url":"https://..."}` | 201 `{"slug":"vip","url":"https://..."}` |
| `PATCH /api/v1/links/{slug}` | `{"url":"https://novo"}` | 200 `{"slug":"vip","url":"https://novo"}` |

**Erros, sempre em JSON** `{"error":"mensagem"}`: 400 para dados inválidos, 404 se o slug não existe, 409 no POST se o slug já existe.

**Regras importantes**

1. Guarde e devolva a `url` exatamente como foi recebida. O painel relê o link para confirmar a troca.
2. Aceite só `http://` e `https://`. O slug aceita letras, números, `-` e `_`.
3. Use a mesma tabela de links da tela atual: um link criado pela API aparece em "Meus Links" e mantém os cliques.
4. O redirecionamento de `clickli.pro/{slug}` deve responder **302** com `Cache-Control: no-store`. Com 301, o navegador guarda o destino antigo e a troca não funciona para quem já clicou.
5. Se houver cache do link no servidor, limpe na hora do PATCH.

---

## Teste rápido

```bash
curl -H "Authorization: Bearer SUA_CHAVE" https://clickli.pro/api/v1/links
```

Depois, no painel: **Mais > Ajustes**, cole a chave e salve. O painel testa a conexão na hora.
