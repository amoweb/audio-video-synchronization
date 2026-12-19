# Audio Video Synchronization

Vous avez filmé avec une **prise de son séparée** et souhaitez créer une vidéo dont le son est synchronisé avec l’image ? Ajoutez votre enregistrement audio et vos clips : le logiciel mesure le décalage et la dérive, puis produit une vidéo MP4 synchronisée.

Vous pouvez aussi exporter des fichiers WAV synchronisés ou **modifier un projet Blender existant** pour y appliquer la synchronisation.

**ENGLISH.** Have you filmed with a **separate audio recording** and want to create a video whose sound is synchronized with the picture? Add your audio recording and clips: the software measures offset and drift, then produces a synchronized MP4 video. You can also export synchronized WAV files or modify an existing Blender project to apply the synchronization.

## 1. Ajoutez vos médias / Add your media

![Étape Media](images/screenshot01.png)

## 2. Mesurez la synchronisation / Measure synchronization

![Étape Measure drift](images/screenshot02.png)

## 3. Choisissez votre export / Choose your export

![Étape Export](images/screenshot03.png)

## 4. Comment le faire fonctionner / How to run it

Installez **Python 3.9+**, **FFmpeg et FFprobe** avec le filtre `rubberband`, et **Tkinter**. Sous Debian/Ubuntu, installez les outils système avec :

```bash
sudo apt install ffmpeg python3-tk
```

Depuis le dossier du projet, installez les dépendances Python puis lancez l’interface :

```bash
python3 -m pip install -r requirements.txt
python3 audio_sync_gui.py
```

**Sous Windows :**

1. Installez Python depuis [python.org](https://www.python.org/downloads/windows/), en cochant **Add python.exe to PATH** et en laissant **tcl/tk and IDLE** activé.
2. Installez une version de [FFmpeg pour Windows](https://ffmpeg.org/download.html#build-windows) contenant `ffmpeg.exe`, `ffprobe.exe` et le filtre `rubberband`, puis ajoutez son dossier `bin` au `PATH`.
3. Ouvrez un terminal dans le dossier du projet, puis lancez :

```powershell
py -m pip install -r requirements.txt
py audio_sync_gui.py
```

Kimi peut vérifier la présence du filtre avec `ffmpeg -filters | findstr /i rubberband`.

**Blender** est nécessaire uniquement pour modifier un projet Blender.

**ENGLISH.** Install **Python 3.9+**, **FFmpeg and FFprobe** with the `rubberband` filter, and **Tkinter**; on Debian/Ubuntu, use the `apt` command above. On Windows, install Python from python.org with **Add python.exe to PATH** and Tcl/Tk enabled, then install an FFmpeg build with FFprobe and `rubberband` and add its `bin` folder to `PATH`. Run the two `python3` commands on Linux or the two `py` commands on Windows from the project directory. **Blender** is only required to modify a Blender project.

[Installation, utilisation et documentation des commandes / Installation, usage and command documentation](DOCUMENTATION.md).
