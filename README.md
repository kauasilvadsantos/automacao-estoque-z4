# Automação de Estoque Z4

Aplicativo desktop em Python para consultar e movimentar o estoque da Z4 Auto no Tiny/Olist, com localização de peças, cache SQLite e sincronização automática.

## Funcionalidades

- Consulta de produtos, saldos e localização física.
- Entradas, saídas e balanços, incluindo lançamentos em lote e rascunhos locais.
- Alteração da localização de produtos e consulta por código/SKU.
- Autenticação OAuth2 na API v3; token v2 opcional para leitura de saldos em massa.
- Sincronização automática de leitura a cada cinco minutos.
- Confirmação antes de movimentações; bloqueio de balanço para zero e de saídas que resultariam em saldo zero ou negativo.
- Temas claro e escuro e identificação do operador.

## Executar no Windows

Requer Python 3.10 ou superior, com Tkinter (incluído na instalação padrão do Python para Windows). O programa usa a biblioteca padrão, sem pacotes adicionais.

```powershell
python estoque_z4.py
```

Também é possível abrir `estoque_z4.bat`. Mantenha `tiny_api.py` na mesma pasta do programa.

1. Abra a aba **Configurações** e informe o Client ID e o Client Secret do aplicativo cadastrado no Tiny.
2. Configure a URI de retorno `http://localhost:8123/callback` também no aplicativo do Tiny e clique em **Conectar ao Tiny**.
3. Sincronize a lista de produtos. O token v2 é opcional para acelerar a leitura de saldos.
4. Confira a operação e o JSON mostrado antes de confirmar qualquer escrita no ERP.

`config_estoque_z4.example.json` contém somente campos vazios como referência. A configuração real, o banco `estoque_z4.db` e os logs são criados localmente e ignorados pelo Git.

## Estrutura

- `estoque_z4.py`: interface, cache local e operações de estoque.
- `tiny_api.py`: cliente HTTP e fluxo OAuth2.
- `estoque_z4.bat`: inicialização no Windows.
- `MUDANCAS.txt`: histórico de alterações fornecido com o projeto.

Desenvolvido por Kauã Silva Santos. A publicação não inclui credenciais, produtos do banco local nem histórico operacional. Validação desta publicação: análise estática e compilação de sintaxe, sem executar movimentações no ERP.
