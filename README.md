# Era Glacial: Preso Numa Caverna na Nevasca

Gerador de vídeo 2D (1920x1080, 30fps) em Python + FFmpeg + Pillow, com narração em português (edge-tts), legendas sincronizadas por frase e animação de stickman em cenário de caverna na Era Glacial.

## Conteúdo
- `roteiro.json` — 30 cenas (~10 min) com metadados (dia, temperatura, ação, clima)
- `video_generator.py` — gera áudio (edge-tts), renderiza frames (Pillow) e monta o vídeo (FFmpeg)
- `requirements.txt` — dependências Python
- `.github/workflows/render.yml` — renderização no GitHub Actions

## Requisitos locais
- Python 3.10+
- FFmpeg/ffprobe instalado (`ffmpeg -version`)

## Uso
```bash
pip install -r requirements.txt
python video_generator.py
```

Saída: `output/video/era_glacial_caverna.mp4`

### Opções úteis
```bash
# Renderizar apenas uma cena
python video_generator.py --scene 22 --output output/video/cena_22.mp4

# Renderizar intervalo
python video_generator.py --from-scene 1 --to-scene 5 --output output/video/parte1.mp4
```

## GitHub Actions
O workflow `Render Video` pode ser disparado manualmente (workflow_dispatch) e publica o MP4 como artifact.
