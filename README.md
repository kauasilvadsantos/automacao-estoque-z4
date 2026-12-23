# Automação de Estoque

[![Testes](https://github.com/kauasilvadsantos/automacao-estoque-z4/actions/workflows/testes.yml/badge.svg)](https://github.com/kauasilvadsantos/automacao-estoque-z4/actions/workflows/testes.yml)

Consulta e movimenta o estoque no Tiny/Olist sem abrir o ERP: acha a peça, mostra onde ela está e lança entrada, saída ou balanço, uma por uma ou em lote. É um programa de Windows em Python, feito para a Z4 Auto Peças.

**Nesta página:** [a regra principal](#a-regra-principal-nunca-zerar-uma-peça-por-engano) · [o que faz](#o-que-faz) · [instalar e usar](#instalar-e-usar) · [como funciona](#como-funciona) · [organização](#organização-do-código) · [testes](#testes) · [segurança](#segurança) · [limites](#limites-conhecidos)

## A regra principal: nunca zerar uma peça por engano

Peça zerada no sistema some dos anúncios e para de vender. Por isso a trava vem antes de qualquer função:

| Movimento | Quando é bloqueado |
| --- | --- |
| Balanço | quantidade zero |
| Saída | maior que o saldo, ou igual a ele |
| Saída | enquanto o saldo atual não foi lido |
| Entrada | quantidade zero ou negativa |

Antes de escrever no Tiny, a tela mostra exatamente o que vai ser enviado e pede confirmação. A sincronização automática só lê.

## O que faz

| Aba | Para quê |
| --- | --- |
| Movimentar estoque | busca a peça, lê o saldo na hora e lança entrada, saída ou balanço |
| Movimentar em lote | várias peças, um tipo de movimento e um depósito |
| Localizações | consulta e troca onde a peça está |
| Localização em lote | troca o endereço de várias peças |
| Histórico | lotes concluídos e em andamento, com quem fez |
| Configurações | acesso ao Tiny, nome do operador e tema claro ou escuro |

Também:

- Busca por SKU, nome ou localização, numa cópia local que responde na hora.
- Rascunho do lote salvo a cada 15 segundos. Fechou sem querer, volta de onde parou.
- Variações aparecem embaixo do produto pai, e kits ficam de fora.
- O nome do operador vai na observação de cada movimento.

## Instalar e usar

Precisa de Python 3.10 ou mais novo, no Windows, com Tkinter (já vem na instalação). Não usa nenhuma biblioteca de fora.

```bash
git clone https://github.com/kauasilvadsantos/automacao-estoque-z4
cd automacao-estoque-z4
python estoque_z4.py
```

**Primeira vez:**

1. No Tiny, crie um aplicativo com a URL de retorno `http://localhost:8123/callback`.
2. Em **Configurações**, informe Client ID, Client Secret e o nome do operador.
3. Clique em **Conectar ao Tiny** e entre pelo navegador.
4. Clique em **Sincronizar agora** para trazer a lista de produtos.

O token da API v2 é opcional. Com ele, os saldos vêm de cem em cem; sem ele, um por um.

## Como funciona

```mermaid
flowchart LR
    T[Tiny] -->|a cada 5 min, só leitura| B[(Cópia local<br>SQLite)]
    B --> U[Busca na tela]
    U --> V{Passa na trava?}
    V -->|não| N[Avisa o motivo]
    V -->|sim| C[Mostra o envio<br>e pede confirmação]
    C -->|confirmou| T
```

Decisões que vieram do uso:

- **Resposta atrasada não vale.** Ao clicar rápido em várias peças, o saldo de uma podia aparecer na outra. Cada clique ganha um número, e resposta velha é descartada.
- **Localização sem mexer no saldo.** A API pede o cadastro inteiro para trocar o endereço. O programa tira os campos de saldo antes de enviar.
- **Produto apagado no Tiny sai da cópia,** mas só quando a lista foi lida até o fim.
- **Ritmo controlado.** No máximo uma chamada a cada 1,1 segundo e, no limite, espera e repete.

## Organização do código

```
estoque_z4.py       abre o programa
estoque/
  regras.py         a trava e a leitura dos campos do Tiny
  banco.py          cópia local: produtos, movimentos e lotes
  leitura.py        do Tiny para a cópia local
  tiny_api.py       API v2 e v3, login e ritmo das chamadas
  dialogos.py       janelas de confirmação
  tela.py           a janela e as abas
  tema.py           cores e fontes
  ajustes.py        endereços da API e nomes de campo
tests/              testes das regras e da sincronização
docs/MUDANCAS.txt   o que mudou em cada rodada
```

## Testes

```bash
pip install pytest
pytest
```

São oito casos da trava de estoque, a soma de depósitos, a troca de localização sem tocar no saldo e uma sincronização completa com um Tiny de mentira. Rodam no GitHub a cada envio.

## Segurança

O acesso (`config_estoque_z4.json`), a cópia dos produtos (`estoque_z4.db`) e os logs ficam só no computador de quem usa e estão no `.gitignore`.

## Limites conhecidos

- `tela.py` ainda concentra as seis abas em um arquivo só. Separar uma por uma é o próximo passo.
- A cópia local é de um computador. Duas pessoas veem o mesmo Tiny, mas cada uma tem o seu histórico de lotes.

---

Desenvolvido por [Kauã Silva Santos](https://kauasilvadsantos.github.io/portfolio/#estoque)

[Portfólio](https://kauasilvadsantos.github.io/portfolio/) · [LinkedIn](https://www.linkedin.com/in/kau%C3%A3-santos-730109321/) · [Outros projetos](https://github.com/kauasilvadsantos)
