# Print3D Quote

Imagem do cliente → modelo 3D (Hunyuan3D-2, local na GPU) → STL limpo e em escala → fatiamento no OrcaSlicer → orçamento.

## Como funciona
1. **Novo pedido**: envie a foto, informe a altura final em mm (a foto não tem escala) e o cliente. Também aceita um STL/OBJ/3MF pronto para só orçar.
1b. **Seleção do objeto** (fotos com vários itens): descreva o objeto em português (GroundingDINO + tradução MarianMT) e/ou clique nele; clique com o botão direito no que não faz parte da peça (ex.: celular apoiado). O SAM 2 gera a máscara e só o recorte vai para a IA. Sem seleção, usa a foto inteira com remoção de fundo automática.
2. **Geração**: o worker de GPU remove o fundo, roda o Hunyuan3D (só geometria, sem textura) e gera N variações (seeds diferentes).
3. **Limpeza**: Y-up→Z-up, remove flutuantes, fecha buracos, reduz faces, escala, base plana opcional. Mostra se a malha está fechada (watertight).
   **Dimensões**: X/Y/Z em mm com cadeado — travado escala proporcionalmente (ou por %); destravado altera um eixo só. Sempre refeito a partir da malha bruta da IA, sem perda.
4. **Orçamento**: fatia o STL com o CLI do OrcaSlicer usando seus perfis de usuário (impressora/processo/filamento) e lê tempo e gramas do G-code. Sem perfil de filamento configurado, usa uma estimativa por volume.
   `total = max(mínimo, (material×(1+perdas) + máquina + energia + mão de obra + taxa IA) × (1+margem))`

## Vistas extras (multivista)

A foto de frente esconde a profundidade: um cone apontando para a câmera e um seio arredondado parecem iguais. Na etapa de seleção, o painel **Vistas extras** aceita a lateral esquerda (rosto virado para a esquerda da imagem), as costas e a lateral direita. Com qualquer vista presente, a geração usa o **Hunyuan3D-2mv**, que funde todas as vistas num único modelo.

- **Fotos reais:** "Enviar foto" em cada vista. O fundo é removido automaticamente.
- **Por IA (MV-Adapter):** gera as vistas a partir do recorte da frente, com prompt e prompt negativo para corrigir o que a frente não mostra (~4 min na RTX 5070 Ti, com barra de progresso). As vistas geradas entram como **aguardando aceite**: aceite cada uma, ou rejeite e gere de novo só as rejeitadas com outro prompt ou seed. O botão "Gerar modelo 3D" fica bloqueado enquanto houver vista pendente. Requer o MV-Adapter em `vendor/MV-Adapter`:

  ```
  git clone https://github.com/huanngzh/MV-Adapter vendor/MV-Adapter
  ```

  Na primeira execução, ele baixa o SDXL base (~7 GB), o VAE fp16-fix e o adaptador. O pacote é usado direto do clone (sem `pip install`); as funções de câmera que dependem de `nvdiffrast`/`triton` foram portadas em `backend/app/ai/views.py`.

## Revisar um pedido e gerar de novo

Em um pedido concluído (ou com erro), **Revisar vistas e parâmetros** abre um rascunho com a mesma foto, recorte, vistas e parâmetros. Nele dá para refazer, trocar ou baixar e editar cada vista, e mudar modelo, octree, steps, guidance, variações, seed, altura e base antes de gerar. O pedido original não é alterado.

## Cortes com encaixe

Aba **Cortes** de cada variação: até 6 planos (horizontal ou vertical, com inclinação), cortados por booleana exata, com faces planas e fechadas.

- **Seções:** um plano pode atravessar mais de uma parte (ex.: pescoço e trança). Clique na seção, no modelo ou na lista, para escolher entre cortar e manter inteira.
- **Encaixes:** cubo, trapézio ou cone, de 1 a 4 por seção, com folga ajustável (0,15 mm por lado). Largura e profundidade automáticas se ficarem em 0. Se o tamanho pedido não couber, ele é reduzido com aviso; seções finas demais ficam sem encaixe.
- **Saída:** um STL por peça, já na mesa, e um ZIP. O orçamento **Peças cortadas + montagem** fatia cada peça e soma a mão de obra de montagem.

Ao redimensionar o modelo, a posição dos cortes é mantida, mas é preciso cortar de novo.

## Multicolor (até 4 cores)

Aba **Cores** de cada variação:

1. **Pintar regiões (multicolor)**: "Detectar regiões" divide a malha nos vincos (onde uma parte encontra a outra), com agrupamento hierárquico sobre a concavidade. Monte a paleta (até 4 cores, cada uma com seu material) e clique nas regiões do modelo para pintar. O botão direito volta para a cor base. O app gera um **3MF pintado** (atributo `paint_color` do Orca/Bambu), que abre no OrcaSlicer já com as cores, e o orçamento **Multicolor** fatia esse 3MF com um filamento por cor. Tempo e purga das trocas já entram no cálculo.
2. **Peças para colar**: cada cor vira um sólido fechado separado. A superfície externa é a original e as faces de colagem ficam na divisa interna entre as cores. Baixe os STLs (ou o ZIP) e use o orçamento **Peças separadas**, que fatia cada peça com o material da sua cor e soma o tempo de colagem por peça (Configurações → "Colagem/acabamento por peça").

A pintura sobrevive a redimensionamentos e a uma nova detecção de regiões.

## Estrutura
```
backend/app/ai/hunyuan.py     imagem → malha (Hunyuan3D-2 / 2mini, turbo)
backend/app/ai/segment.py     seleção do objeto: SAM 2, GroundingDINO, tradução PT→EN
backend/app/mesh/process.py   reparo, escala, STL
backend/app/slicer/orca.py    perfis Orca (resolve "inherits"), CLI, parser de G-code, estimativa
backend/app/pricing.py        fórmula de orçamento (testada)
backend/app/worker.py         fila de 1 worker GPU
backend/app/main.py           API FastAPI
frontend/                     React + three.js
benchmark/run.py              app x ComfyUI
```

## Instalação (Windows, RTX 50xx)
O C: estava sem espaço, então o ambiente Python e o cache dos modelos ficam em `D:\print3d-quote-runtime`.

```powershell
python -m venv D:\print3d-quote-runtime\venv
$py = "D:\print3d-quote-runtime\venv\Scripts\python.exe"
& $py -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
& $py -m pip install -r backend\requirements.txt
git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.git vendor\Hunyuan3D-2
& $py -m pip install -e vendor\Hunyuan3D-2 --no-deps
cd frontend; npm install
```
`.env` define `HF_HOME` (onde os pesos são baixados na primeira geração: ~5 GB para 2mini, ~10 GB para 2.0).

## Rodar
```powershell
.\run.ps1          # backend :8000 + frontend :5173
.\run.ps1 -Mock    # sem GPU (formas fictícias), para testar fluxo/orçamento
```
Produção local: `cd frontend; npm run build` — o backend passa a servir a UI em http://127.0.0.1:8000.

Primeiro acesso: **Configurações** → escolha impressora e processo do Orca, associe cada material a um perfil de filamento e preencha custos/margem. As listas mostram os seus perfis e os padrão do Orca que servem na impressora escolhida; um processo de outra impressora distorce muito o tempo (ex.: 5h34 em vez de 2h10), por isso o app avisa.

## Testes
```powershell
cd backend; & $py -m pytest
```

## Benchmark x ComfyUI
```powershell
& $py benchmark\run.py --models 2mini 2.0
& $py benchmark\run.py --comfy http://127.0.0.1:8188 --workflow workflow_api.json   # exporte com "Save (API Format)"
```
Gera `benchmark/results/<data>/report.html` com tempo, VRAM, faces, watertight, volume e os STLs.

## Licença do modelo
Hunyuan3D 2.0 usa a *Tencent Hunyuan 3D 2.0 Community License*: uso comercial permitido fora da UE, Reino Unido e Coreia do Sul, com limite de 1 milhão de usuários ativos/mês. Os STLs gerados (Outputs) são seus.

## Próximos passos (versão web)
Docker, autenticação, fila Redis/RQ no lugar de `worker.py`, storage S3, GPU separada do servidor web, aprovação manual antes de enviar o orçamento.
