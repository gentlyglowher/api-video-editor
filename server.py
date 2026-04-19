import os
import tempfile
import subprocess
import json
import shutil
import re
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

def format_ass_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"

def generate_ass_subtitles(transcript_words, output_path):
    """
    Génère un fichier .ass où la boîte de highlight fit PARFAITEMENT.
    Utilise le BorderStyle 3 avec un effet de bordure épaisse pour simuler l'arrondi.
    """
    # Couleurs BGR
    rose = "&HB563E9&"
    jaune = "&H85D0FD&"
    noir = "&H000000&"
    transparent = "&HFFFFFF&" # Alpha FF = invisible

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1920\n"
        "PlayResY: 1080\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        
        # STYLE DU TEXTE (Couche supérieure)
        # On met un contour noir pour détacher le rose du jaune
        f"Style: TextStyle,Comic Sans MS,70,{rose},{rose},{noir},{noir},"
        "1,0,0,0,100,100,0,0,1,3,0,2,30,30,150,1\n"
        
        # STYLE DE LA BOÎTE (Couche inférieure)
        # BorderStyle 3 = Boîte opaque. On utilise Outline pour agrandir un peu la boîte (padding)
        f"Style: BoxStyle,Comic Sans MS,70,{jaune},{jaune},{jaune},{noir},"
        "1,0,0,0,100,100,0,0,3,10,0,2,30,30,150,1\n\n"
        
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    lines = []
    current_line_words = []
    
    grouped_lines = []
    for i, word_data in enumerate(transcript_words):
        current_line_words.append(word_data)
        is_last = (i == len(transcript_words) - 1)
        pause = 0 if is_last else transcript_words[i+1]['start'] - word_data['end']
        if len(current_line_words) >= 3 or pause > 0.3 or is_last:
            grouped_lines.append(current_line_words)
            current_line_words = []

    for line_words in grouped_lines:
        phrase_end = line_words[-1]['end']
        
        for j, target_word in enumerate(line_words):
            start_str = format_ass_time(target_word['start'])
            # Durée du highlight calée sur le mot
            word_duration = line_words[j+1]['start'] if j+1 < len(line_words) else phrase_end
            end_str = format_ass_time(word_duration)
            
            # --- CONSTRUCTION DE LA BOÎTE (Layer 0) ---
            # On utilise \blur7 pour arrondir visuellement les coins de la boîte native
            box_text = ""
            for k, w in enumerate(line_words):
                wt = w['word'].upper()
                if k == j:
                    # On affiche le rectangle jaune (\blur pour l'arrondi)
                    box_text += f"{{\\blur7\\1a&H00&\\3a&H00&}}{wt} "
                else:
                    # On cache la boîte pour les autres mots mais on garde l'espace (\1aFF)
                    box_text += f"{{\\1a&HFF&\\3a&HFF&}}{wt} "

            lines.append(f"Dialogue: 0,{start_str},{end_str},BoxStyle,,0,0,0,,{box_text.strip()}")
            
            # --- CONSTRUCTION DU TEXTE ROSE (Layer 1) ---
            # Texte fixe qui ne bouge pas, superposé exactement
            full_phrase = " ".join([w['word'].upper() for w in line_words])
            lines.append(f"Dialogue: 1,{start_str},{end_str},TextStyle,,0,0,0,,{full_phrase}")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines))

# ... (Reste du code serveur inchangé) ...

# --- LOGIQUE SERVEUR VIDÉO (IDENTIQUE) ---

def cleanup_temp_dir(temp_dir: str):
    try:
        shutil.rmtree(temp_dir)
    except Exception as e:
        print(f"Erreur lors du nettoyage: {e}")

def align_chunks_with_transcript(chunks, words):
    def clean(s):
        return re.sub(r'[^\w\s]', '', s.lower()).strip()
    transcript_words = [clean(w['word']) for w in words]
    aligned = []
    search_start = 0
    for chunk in chunks:
        chunk_text = clean(chunk['text'])
        chunk_words = chunk_text.split()
        best_match_idx = -1
        best_score = 0
        max_window = min(len(transcript_words), search_start + 200)
        for j in range(search_start, max_window):
            matches = sum(1 for k, cw in enumerate(chunk_words) if j + k < len(transcript_words) and transcript_words[j+k] == cw)
            score = matches / len(chunk_words) if chunk_words else 0
            if score > best_score:
                best_score = score
                best_match_idx = j
                if score > 0.9: break
        if best_score > 0.6:
            start_idx = best_match_idx
            end_idx = min(start_idx + len(chunk_words), len(words))
        else:
            start_idx = search_start
            end_idx = min(start_idx + max(1, len(chunk_words)), len(words))
        start_time = words[start_idx]['start'] if start_idx < len(words) else (aligned[-1]['endTime'] if aligned else 0)
        end_time = words[end_idx-1]['end'] if end_idx <= len(words) else words[-1]['end']
        aligned.append({**chunk, "startTime": start_time, "endTime": end_time})
        search_start = end_idx
    for i in range(len(aligned)-1):
        aligned[i]['endTime'] = aligned[i+1]['startTime']
    return aligned

@app.post("/generate")
async def generate_video(
    background_tasks: BackgroundTasks,
    audio: UploadFile = File(...),
    mapping: UploadFile = File(...),
    transcript: UploadFile = File(...),
    images: list[UploadFile] = File(...),
    logo: UploadFile | None = File(None), # Ajoute ceci
    music: UploadFile | None = File(None),
    volume: float = Form(0.15),
    width: int = Form(1920),  # Inversé ici
    height: int = Form(1080),  # Inversé ici
    fps: int = Form(30)
):
    temp_dir = tempfile.mkdtemp()
    tmp = Path(temp_dir)

    logo_path = None
    if logo:
        logo_path = tmp / "logo.png"
        with open(logo_path, "wb") as f: f.write(await logo.read())

    try:
        audio_path = tmp / "voice.wav"
        with open(audio_path, "wb") as f: f.write(await audio.read())
        mapping_data = json.loads(await mapping.read())
        transcript_data = json.loads(await transcript.read())
        images_dir = tmp / "images"; images_dir.mkdir()
        saved_images = {}
        for img in images:
            filepath = images_dir / img.filename
            with open(filepath, "wb") as f: f.write(await img.read())
            saved_images[img.filename] = filepath
        music_path = None
        if music:
            music_path = tmp / "music.mp3"
            with open(music_path, "wb") as f: f.write(await music.read())

        # aligned = align_chunks_with_transcript(mapping_data["chunks"], transcript_data)
        aligned = align_chunks_with_transcript(mapping_data, transcript_data)
        video_parts = []
        for i, seg in enumerate(aligned):
            img_path = saved_images[seg["imageFileName"]]
            duration = max(0.1, seg["endTime"] - seg["startTime"])
            part_path = tmp / f"part_{i}.mp4"
            cmd_zoom = [
                "ffmpeg", "-y", "-loop", "1", "-i", str(img_path),
                "-vf", f"zoompan=z='min(zoom+0.0015,1.2)':d={int(duration*fps)}:s={width}x{height}:fps={fps}",
                "-t", str(duration), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(part_path)
            ]
            subprocess.run(cmd_zoom, check=True)
            video_parts.append(part_path)

        parts_list = tmp / "parts.txt"
        with open(parts_list, "w") as f:
            for p in video_parts: f.write(f"file '{p.as_posix()}'\n")
        video_raw = tmp / "video_raw.mp4"
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(parts_list), "-c", "copy", str(video_raw)], check=True)

        audio_final = tmp / "audio_final.m4a"
        if music_path:
            subprocess.run([
                "ffmpeg", "-y", "-i", str(audio_path), "-i", str(music_path),
                "-filter_complex", f"[0:a]dynaudnorm[voice];[1:a]volume={volume}[music];[voice][music]amix=inputs=2:duration=first",
                "-c:a", "aac", str(audio_final)
            ], check=True)
        else:
            subprocess.run(["ffmpeg", "-y", "-i", str(audio_path), "-af", "dynaudnorm", "-c:a", "aac", str(audio_final)], check=True)

        # GÉNÉRATION DES SOUS-TITRES AVEC COINS ARRONDIS
        ass_path = tmp / "subtitles.ass"
        generate_ass_subtitles(transcript_data, ass_path)
        ass_filter_path = str(ass_path).replace("\\", "/").replace(":", "\\:")

        output_video = tmp / "output.mp4"
        # On prépare la commande FFmpeg
        # On définit le padding (50px) et la largeur du logo (200px)
        padding = 50
        logo_width = 200

        if logo_path:
            # Si on a un logo, on utilise filter_complex pour combiner :
            # 1. Sous-titres sur la vidéo
            # 2. Redimensionnement du logo
            # 3. Overlay du logo en bas à droite (W-w-padding : H-h-padding)
            cmd = [
                "ffmpeg", "-y",
                "-i", str(video_raw),
                "-i", str(audio_final),
                "-i", str(logo_path),
                "-filter_complex", 
                f"[0:v]subtitles='{ass_filter_path}'[v_sub];" +
                f"[2:v]scale={logo_width}:-1[v_logo];" +
                f"[v_sub][v_logo]overlay=main_w-overlay_w-{padding}:main_h-overlay_h-{padding}[v_final]",
                "-map", "[v_final]",
                "-map", "1:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-c:a", "copy", "-shortest",
                str(output_video)
            ]
        else:
            # Commande standard sans logo
            cmd = [
                "ffmpeg", "-y",
                "-i", str(video_raw),
                "-i", str(audio_final),
                "-vf", f"subtitles='{ass_filter_path}'",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-c:a", "copy", "-shortest",
                str(output_video)
            ]

        subprocess.run(cmd, check=True)

        background_tasks.add_task(cleanup_temp_dir, temp_dir)
        return FileResponse(path=str(output_video), media_type="video/mp4", filename="rounded_final.mp4")

    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        return JSONResponse(status_code=500, content={"error": str(e)})

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=5000)