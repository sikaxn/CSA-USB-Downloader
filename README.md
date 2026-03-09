# CSA USB Downloader

PyQt-based downloader for CSA/FRC software lists hosted in a GitHub repository.

## Demo

![CSA USB Downloader Demo](images/downloader.gif)
![CSA USB Verifier Demo](images/verify.gif)

## Features

- Fetch JSON list files from configured GitHub API folder.
- Load software entries from selected JSON.
- Select software with checkboxes.
- Toggle selections by tag.
- Download with per-item progress bars.
- Set max parallel download tasks.
- Cancel active downloads.
- Verify local files with MD5 (Step 6).

## Requirements

- Windows
- Python 3.10+
- PyQt6

Install:

```powershell
pip install -r requirements.txt
```

## Run

```powershell
python main.py
```

## Build EXE

```bat
build_pyinstaller.bat
```

Build output:

- `dist\CSA-USB-Downloader\`

## Config

Edit `config.json`:

```json
{
  "repo_api_lists_url": "https://api.github.com/repos/JamieSinn/CSA-USB-Tool/contents/Lists"
}
```
