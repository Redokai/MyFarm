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

Primeiro acesso: **Configurações** → escolha impressora e processo do Orca, associe cada material a um perfil de filamento e preencha custos/margem.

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
