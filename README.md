<img src="docs/icon.svg" width="112" alt="">

# Storage Benchmark Pro

Speicherkarten, SSDs und Festplatten testen, bevor sie auf dem Set versagen. Für professionelle Foto- und Videoproduktionen: für DITs, Kameraleute, Fotografinnen und Fotografen, Verleih und Postproduktion.

*[English summary below](#english)*

![Programmfenster mit den vier Tests](docs/screenshot.png)

## Was es beantwortet

| Test | Frage | So wird gemessen |
| --- | --- | --- |
| **Dauertempo** | Wie schnell schreibt die Karte auf Dauer? | Schreibt so schnell wie möglich und zeigt den tiefsten Schnitt über 5 Sekunden, nicht nur die Spitze |
| **Aufnahme** | Hält sie die Datenrate meiner Kamera? | Schreibt mit fester Datenrate wie eine Kamera und misst den Rückstand |
| **Lesetempo** | Wie schnell kopiere ich das Material? | Schreibt Testdaten und liest sie zurück |
| **Echtheit** | Hat die Karte wirklich so viel Platz? | Füllt den freien Platz, liest alles zurück und vergleicht jedes Byte |

Nach dem Dauertempo- und dem Aufnahmetest siehst du, für welche Tempoklassen es reicht: V10 bis V90 und VPG 200 bis VPG 1600. Das ist ein Vergleich mit deinem Messwert, keine offizielle Zertifizierung. Den Verlauf kannst du als CSV speichern.

## Herunterladen

**[Neuste Version für Mac und Windows](https://github.com/markuh29/storage-benchmark-pro/releases/latest)**. Python brauchst du dafür nicht.

### Mac

Für Apple Silicon und Intel, ab macOS 11.

1. ZIP entpacken und **Storage Benchmark Pro** in den Ordner **Programme** ziehen.
2. App öffnen. macOS blockiert sie beim ersten Mal, weil sie nicht bei Apple registriert ist. Schliesse die Meldung mit **Fertig**.
3. **Systemeinstellungen → Datenschutz & Sicherheit** öffnen, nach unten scrollen und **Dennoch öffnen** wählen. Auf älteren Systemen geht auch Rechtsklick auf die App und **Öffnen**.

Danach startet sie normal. Fragt macOS nach dem Zugriff auf das Laufwerk, erlaube ihn, sonst kann die App dort nicht testen.

### Windows

Für Windows 10 und 11 mit 64 Bit.

1. ZIP mit Rechtsklick und **Alle extrahieren** entpacken. Lass alle Dateien im Ordner zusammen, die App braucht sie.
2. **Storage Benchmark Pro.exe** öffnen. Windows warnt beim ersten Mal, weil die App nicht signiert ist. Wähle **Weitere Informationen → Trotzdem ausführen**.

Das Fenster braucht Microsoft WebView2. Unter Windows 11 ist es dabei, auf Windows 10 meistens auch. Fehlt es, öffnet sich die Bedienung im Browser.

## Mit Python starten

Für Linux oder wenn du den Quellcode nutzen willst. Du brauchst Python 3.9 oder neuer.

```sh
git clone https://github.com/markuh29/storage-benchmark-pro.git
cd storage-benchmark-pro
python3 -m pip install -r requirements.txt
python3 program.py
```

Unter Windows schreibst du `py` statt `python3`. Der Befehl mit `pip` ist nur für das eigene Fenster nötig, ohne ihn öffnet sich die Bedienung im Browser. Ohne Git: oben auf **Code → Download ZIP** klicken und entpacken.

Das Programm läuft nur auf deinem Computer und sendet keine Daten ins Internet. Schliesst du das Fenster während eines Tests, fragt es nach, bricht ab und löscht die Testdateien. Im Browser läuft der Test nach dem Schliessen des Tabs noch fertig, dann beendet sich das Programm.

## Vor dem Test

- **Sichere die Karte zuerst.** Das Programm löscht nur seine eigenen Testdateien. Auf gefälschten Karten kann aber jedes Schreiben alte Daten zerstören.
- **Teste Karte, Leser und Kabel so, wie du sie benutzt.** Gemessen wird die ganze Kette, das langsamste Teil bestimmt das Ergebnis. Die Kamera selbst kann schneller oder langsamer schreiben.
- **Miss mindestens 30 Sekunden.** Kurze Tests messen oft nur den schnellen Zwischenspeicher des Laufwerks.
- **Prüfe die Echtheit auf der leeren Karte.** Bereits belegter Platz wird nicht geprüft.
- **Rechne Mbit/s um:** geteilt durch 8 ergibt MB/s. Ein Codec mit 600 Mbit/s braucht 75 MB/s.

Jeder Test schreibt echte Daten und nutzt den Speicher entsprechend ab. Für einzelne Prüfungen spielt das kaum eine Rolle.

## Systeme

| System | Stand |
| --- | --- |
| macOS | Entwickelt und getestet auf Apple Silicon. |
| Windows | Automatisch getestet auf einem virtuellen Rechner, noch nicht mit echten Karten. |
| Linux | Automatisch getestet auf einem virtuellen Rechner, noch nicht mit echten Karten. |

Beim Zurücklesen umgeht das Programm auf allen drei Systemen den Arbeitsspeicher, damit wirklich das Laufwerk gemessen wird.

Rückmeldungen zu Linux und Windows sind willkommen, am besten als Issue mit System, Laufwerk und Kartenleser.

Ist `smartctl` aus den [smartmontools](https://www.smartmontools.org) installiert, zeigt das Programm während des Tests die Temperatur an, sofern das Laufwerk sie meldet.

## App selbst bauen

```sh
python3 -m pip install pyinstaller -r requirements.txt
python3 -m PyInstaller --noconfirm storage-benchmark-pro.spec
```

Die App liegt danach in `dist/`, für das System, auf dem du baust. Auf dem Mac läuft sie nur mit dem gleichen Prozessortyp. Mit Python von [python.org](https://www.python.org) baust du sie für Apple Silicon und Intel zugleich: Setz `TARGET_ARCH=universal2` vor den zweiten Befehl.

## English

Storage Benchmark Pro tests memory cards, SSDs and hard drives for professional photo and video production. It measures sustained write speed, checks whether a card keeps up with your camera's data rate, measures read speed, and detects fake-capacity cards by writing, reading back and comparing every byte.

**Windows (64-bit):** [download the ZIP](https://github.com/markuh29/storage-benchmark-pro/releases/latest), extract it and run the .exe. It is not signed, so choose **More info → Run anyway** at the SmartScreen warning. **Mac:** [download the app](https://github.com/markuh29/storage-benchmark-pro/releases/latest) (Apple Silicon and Intel). It is not notarized by Apple, so macOS blocks it the first time: go to System Settings → Privacy & Security and choose **Open Anyway**. **Linux:** with Python 3.9 or newer, run `python3 program.py`. It opens in its own window if `requirements.txt` is installed, otherwise in your browser. Everything stays on your computer. **The interface is in German only for now**; translations are welcome.

Back up the card first: on counterfeit cards, any write can destroy existing data. Developed and tested on macOS. Windows and Linux are tested automatically on virtual machines, but not yet with real cards.

## Lizenz

[MIT](LICENSE): frei nutzbar, auch kommerziell.

Von [smotographers.com](https://smotographers.com)
