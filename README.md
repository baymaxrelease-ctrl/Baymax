# Baymax · assistente sanitario personale

Applicazione desktop per Windows ispirata a Baymax (Big Hero 6).
Baymax ascolta, risponde e dà consigli di benessere usando l'intelligenza artificiale di Google Gemini.

## Scarica e installa

1. Vai nella sezione **[Releases](../../releases/latest)** e scarica `BaymaxSetup.exe`.
2. Avvia il file. Se Windows mostra l'avviso blu di SmartScreen, clicca **Ulteriori informazioni → Esegui comunque**
   (succede con tutti i programmi senza firma digitale).
3. Durante l'installazione incolla la tua **chiave API di Gemini**.
   Puoi crearne una gratis su [aistudio.google.com](https://aistudio.google.com/apikey).
   Se la salti, Baymax te la chiede al primo avvio. Per cambiarla in seguito premi **Ctrl+K**
   dentro l'app (oppure modifica il file `.env` in `%LOCALAPPDATA%\Programs\Baymax`).

Non servono permessi da amministratore. Per disinstallare: *Impostazioni → App → Baymax → Disinstalla*.

## Aggiornamenti

Baymax controlla da solo, a ogni avvio, se su GitHub c'è una versione nuova.
Se la trova, ti chiede se vuoi aggiornare: scarica il nuovo setup, si chiude, si aggiorna e si riapre,
mantenendo la chiave e le impostazioni. Per controllare a mano premi **Ctrl+U** dentro l'app.

## Pubblicare una nuova versione

1. Alza il numero di versione in **due** posti (devono essere uguali):
   - `APP_VERSION` in `app/gui.py`
   - `AppVersion` in `installer/BaymaxSetup.iss`
2. Ricompila l'app e il setup (vedi sotto).
3. Su GitHub crea una release con tag `v<versione>` (es. `v1.0.1`) e allega `BaymaxSetup.exe`
   con questo nome esatto. Chi ha Baymax installato riceverà l'aggiornamento al prossimo avvio.

## Struttura del progetto

```
app/
  gui.py            interfaccia grafica (PyQt6) e logica di Baymax
  main.py           prova di collegamento a Gemini da terminale
  make_icon.py      genera l'icona dell'app
  logo.ico / .png   icona
  Baymax.spec       configurazione di PyInstaller
  .env.example      modello del file con la chiave API
  requirements.txt  librerie necessarie
installer/
  BaymaxSetup.iss   script di Inno Setup che crea BaymaxSetup.exe
```

## Avviare il codice sorgente

```powershell
cd app
pip install -r requirements.txt
copy .env.example .env      # poi apri .env e incolla la tua chiave
python gui.py
```

## Ricreare l'eseguibile e il setup

```powershell
cd app
pyinstaller Baymax.spec                 # crea app\dist\Baymax.exe
cd ..\installer
ISCC.exe BaymaxSetup.iss                # crea installer\Output\BaymaxSetup.exe
```

`ISCC.exe` fa parte di [Inno Setup 6](https://jrsoftware.org/isinfo.php).

## Sicurezza

Il file `.env` contiene la chiave personale e **non deve mai essere caricato** su GitHub:
è già escluso dal `.gitignore`.
