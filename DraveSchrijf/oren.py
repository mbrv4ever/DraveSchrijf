# -*- coding: utf-8 -*-
"""oren.py - DraveJavis luistert: knop ingedrukt houden = opnemen, loslaten = omzetten naar tekst.

Opnemen met sounddevice, omzetten met faster-whisper (OpenAI Whisper, draait offline op de CPU).
Het whisper-model wordt de eerste keer gedownload naar de datamap van DraveJavis.
"""
from __future__ import annotations

import difflib
import os
import re
import threading

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None
try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None

# Namen die de spraakherkenning anders verkeerd schrijft (je kunt er in Instellingen zelf woorden bij zetten)
STANDAARD_WOORDEN = ["DraveSchrijf", "Dravenlock", "Drave", "Leon", "Claudio"]

# Zinnen die Whisper soms verzint uit stilte of ruis (spookzinnen) - die gooien we weg
SPOOKZINNEN = ["ondertiteld door", "ondertiteling", "bedankt voor het kijken", "bedankt voor het luisteren",
               "tot de volgende keer", "abonneer", "amara.org", "tv gelderland", "copyright",
               "thank you for watching", "subtitles by", "muziek", "applaus"]

# Hint voor het oor: zo weet Whisper dat er rustig Nederlands met een Gelderse tongval komt
DIALECT_HINT = ("Dit is rustig en zacht gesproken Nederlands, met een Gelderse en Brabantse tongval. "
                "Gewone zinnen voor een brief, een boek of een verhaal.")

MODELLEN = [("tiny", "Heel snel, minder precies"), ("base", "Snel (aanbevolen)"),
            ("small", "Preciezer, trager"), ("medium", "Heel precies, traag")]


class Oren:
    def __init__(self, modelmap, grootte="base", taal="nl", sr=16000):
        self.modelmap = modelmap
        self.grootte = grootte
        self.taal = taal
        self.sr = sr
        self._stroom = None
        self._stukken = []
        self.neemt_op = False
        self._model = None
        self._model_grootte = None
        self.status = "klaar" if self.beschikbaar() else "geen_microfoon"
        self._lock = threading.Lock()
        self._niveau = 0.0
        self.woorden = list(STANDAARD_WOORDEN)
        self.vervang = {}            # verbeterlijst: fout verstaan (kleine letters) -> zo moet het

    def zet_woorden(self, eigen):
        """eigen = tekst met komma's, bijvoorbeeld 'Max, Sanne, Bello'"""
        extra = [w.strip() for w in re.split(r"[,;\n]", eigen or "") if w.strip()]
        self.woorden = list(dict.fromkeys(STANDAARD_WOORDEN + extra))

    def _verbeter(self, tekst):
        """Woorden die bijna een bekende naam zijn (drevschrijf -> DraveSchrijf) goed schrijven."""
        if not tekst:
            return tekst
        laag = {w.lower(): w for w in self.woorden if " " not in w}

        def een(m):
            w = m.group(0)
            goed = self.vervang.get(w.lower())
            if goed:                                   # uit de verbeterlijst: altijd zo
                return goed[0].upper() + goed[1:] if w[:1].isupper() and goed[:1].islower() else goed
            if len(w) < 4:
                return w
            if w.lower() in laag:
                return laag[w.lower()]
            beste = difflib.get_close_matches(w.lower(), list(laag), n=1, cutoff=0.82)
            if beste and beste[0][0] == w.lower()[0]:
                return laag[beste[0]]
            return w
        return re.sub(r"[A-Za-zÀ-ÿ]+", een, tekst)

    def beschikbaar(self):
        return sd is not None and np is not None

    def heeft_microfoon(self):
        if not self.beschikbaar():
            return False
        try:
            return any(d.get("max_input_channels", 0) > 0 for d in sd.query_devices())
        except Exception:
            return False

    # ------------------------------------------------------------ opnemen
    def start(self):
        if not self.beschikbaar() or self.neemt_op:
            return False
        self._stukken = []
        try:
            self._stroom = sd.InputStream(samplerate=self.sr, channels=1, dtype="float32", callback=self._cb)
            self._stroom.start()
            self.neemt_op = True
            return True
        except Exception:
            self._stroom = None
            self.neemt_op = False
            self.status = "geen_microfoon"
            return False

    def _cb(self, indata, frames, tijd, status):
        try:
            self._stukken.append(indata.copy())
            # gevoeliger meter: ook zacht praten laat het balkje goed uitslaan
            self._niveau = min(1.0, float(np.sqrt(np.sqrt(np.mean(indata ** 2)))) * 3.2)
        except Exception:
            pass

    def stop(self):
        self.neemt_op = False
        try:
            if self._stroom is not None:
                self._stroom.stop()
                self._stroom.close()
        except Exception:
            pass
        self._stroom = None
        self._niveau = 0.0
        if not self._stukken or np is None:
            return None
        try:
            return np.concatenate(self._stukken, axis=0).flatten().astype("float32")
        except Exception:
            return None

    def niveau(self):
        return self._niveau if self.neemt_op else 0.0

    # ------------------------------------------------------------ omzetten
    def _laad(self):
        if self._model is not None and self._model_grootte == self.grootte:
            return True
        with self._lock:
            try:
                from faster_whisper import WhisperModel
            except Exception:
                self.status = "geen_whisper"
                return False
            try:
                self.status = "laden"
                os.makedirs(self.modelmap, exist_ok=True)
                self._model = WhisperModel(self.grootte, device="cpu", compute_type="int8",
                                           download_root=self.modelmap)
                self._model_grootte = self.grootte
                self.status = "klaar"
                return True
            except Exception as e:
                self.status = "mislukt"
                self.fout = str(e)
                return False

    def warm_op(self):
        threading.Thread(target=self._laad, daemon=True).start()

    @staticmethod
    def op_sterkte(audio, doel=0.12, max_versterking=15.0):
        """Zachte stem eerst harder maken (net als bij DraveEmo).
        Kijkt naar de hardste 40% van de stukjes (de stem, niet de stilte) en brengt die naar een vast niveau."""
        try:
            a = audio.astype("float32") - float(np.mean(audio))      # brom/scheefstand eruit
            stuk = 1600                                                # 0,1 seconde
            n = len(a) // stuk
            if n < 2:
                return a
            rms = np.sqrt(np.mean(a[:n * stuk].reshape(n, stuk) ** 2, axis=1))
            rms = np.sort(rms)[::-1]
            stem = float(np.mean(rms[:max(1, int(n * 0.4))]))
            if stem < 1e-5:
                return a
            factor = min(max_versterking, max(1.0, doel / stem))
            return np.clip(a * factor, -1.0, 1.0).astype("float32")
        except Exception:
            return audio

    @staticmethod
    def _geen_spook(tekst):
        t = (tekst or "").strip()
        laag = t.lower().strip(" .,!?")
        if not laag:
            return ""
        for z in SPOOKZINNEN:
            if z in laag and (len(laag) <= len(z) + 30 or "amara" in laag):      # alleen als de hele zin (bijna) de spookzin is
                return ""
        return t

    def naar_tekst(self, audio):
        """Blokkerend: roep aan vanuit een thread."""
        if audio is None or len(audio) < self.sr // 4:
            return ""
        if not self._laad():
            return ""
        audio = self.op_sterkte(audio)
        hulp = ", ".join(self.woorden)
        prompt = DIALECT_HINT + " Namen: " + hulp + "."
        # minder streng stiltefilter: zacht praten wordt niet meer weggeknipt
        vad = dict(threshold=0.3, min_speech_duration_ms=150, min_silence_duration_ms=800, speech_pad_ms=400)
        pogingen = [dict(vad_filter=True, vad_parameters=vad, initial_prompt=prompt, hotwords=hulp),
                    dict(vad_filter=True, initial_prompt=prompt),          # oudere faster-whisper
                    dict()]
        for extra in pogingen:
            try:
                segs, _info = self._model.transcribe(audio, language=self.taal, beam_size=5 if extra else 1, **extra)
                delen = [self._geen_spook(s.text) for s in segs
                         if getattr(s, "no_speech_prob", 0.0) < 0.8]
                return self._verbeter(" ".join(d for d in delen if d).strip())
            except TypeError:
                continue
            except Exception:
                continue
        return ""
