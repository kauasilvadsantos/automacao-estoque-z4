# Automação de Estoque

Consulta e movimenta o estoque no Tiny/Olist sem abrir o ERP: acha a peça, mostra onde ela está e lança entrada, saída ou balanço, uma por uma ou em lote. Programa de Windows em Python, feito para a Z4 Auto Peças.

## A regra que manda no programa: nunca zerar uma peça por engano

- Balanço para zero e saída que zera o saldo são bloqueados.
- Sem saber o saldo atual, a saída não passa.
- Antes de escrever no Tiny, a tela mostra exatamente o que vai ser enviado e pede confirmação.
- A sincronização automática, a cada 5 minutos, só lê.

## O que faz

- Busca por SKU, nome ou localização numa cópia local (SQLite), na hora.
- Movimento e troca de localização em lote, com rascunho salvo sozinho.
- Histórico dos lotes, com quem fez.
- Tema claro e escuro.

## Usar

Precisa de Python 3.10 ou mais novo, no Windows. Não instala nada.

```bash
python estoque_z4.py
```

1. No Tiny, crie um aplicativo com a URL de retorno `http://localhost:8123/callback`.
2. Em **Configurações**, informe Client ID e Client Secret e clique em **Conectar ao Tiny**.
3. Sincronize a lista. O token da API v2 é opcional e acelera a leitura dos saldos.

## Como está organizado

```
estoque_z4.py       abre o programa
estoque/
  regras.py         a trava de nunca zerar e a leitura dos campos
  banco.py          cópia local em SQLite
  leitura.py        Tiny para a cópia local
  tiny_api.py       API do Tiny e login
  dialogos.py       janelas de confirmação
  tela.py, tema.py  a janela e as cores
tests/              testes das regras e da sincronização
docs/MUDANCAS.txt   o que mudou em cada rodada
```

## Segurança

Login, banco e logs ficam só no computador de quem usa e estão no `.gitignore`.

---

Kauã Silva Santos
