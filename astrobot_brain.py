"""
AstroBot — "мозг" на ноутбуке (этап 1).

Ноутбук = уши, глаза и голос робота. Arduino Uno = лицо и тело.
  микрофон ноутбука -> распознавание речи (Google, бесплатно)
  -> Claude (ИИ, характер робота) -> ответ + эмоция + жест
  -> голос через динамик ноутбука (Microsoft Edge TTS, бесплатно)
  -> команды на Arduino по USB: EMO:happy, ANIM:wave, HEAD:70 ...
  веб-камера -> видит лицо -> поворачивает голову, радуется, машет

Установка (один раз):
  cd /var/www/astroboy && ./setup.sh      (создаст .venv и поставит requirements.txt)

Ключ ИИ — в файле .env (его читает ./run.sh):
  GEMINI_API_KEY=...      (по умолчанию, https://aistudio.google.com/apikey)
  или ANTHROPIC_API_KEY=sk-ant-...  + ASTROBOT_LLM=claude
  Модель можно сменить: ASTROBOT_MODEL=gemini-2.5-flash,gemini-3.5-flash-lite (через запятую — запасные)
  Без ключа робот всё равно работает: глаза, камера, касания, ручные команды.

Запуск:
  ./run.sh                                 # то же, что python astrobot_brain.py
  python astrobot_brain.py                 # всё вместе, порт Arduino ищется сам
  python astrobot_brain.py --port COM5     # если не нашёл порт
  python astrobot_brain.py --manual        # только ручные команды с клавиатуры (проверка железа)
  python astrobot_brain.py --no-camera     # без камеры
  python astrobot_brain.py --lang hy       # говорить по-армянски
"""

import argparse
import asyncio
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import serial
import serial.tools.list_ports

# ---------------------------------------------------------------- настройки

WAKE_WORDS = ["астро", "astro", "աստրո"]      # обращение к роботу
# Разговор как с умной колонкой: один раз "Астро" — и дальше говорите без него.
# Если после ответа робота молчать FOLLOWUP_WAIT секунд — разговор закончен, снова нужно "Астро".
FOLLOWUP_WAIT = float(os.environ.get("ASTROBOT_FOLLOWUP", "3"))
BYE_WORDS = ["пока", "хватит", "стоп", "до свидания", "bye", "stop", "ցտեսություն"]
LLM_BACKEND = os.environ.get("ASTROBOT_LLM", "gemini" if os.environ.get("GEMINI_API_KEY") else "claude")
LLM_MODEL = os.environ.get("ASTROBOT_MODEL", "gemini-2.5-flash,gemini-3.5-flash-lite" if LLM_BACKEND == "gemini" else "claude-haiku-5-5")

# Голос: женский голос, поднятый по тону + быстрее = тонкий детский голос робота.
# Тоньше/толще: меняйте pitch (+0Hz обычный, +70Hz совсем тонкий). Можно задать в .env:
#   ASTROBOT_VOICE=ru-RU-SvetlanaNeural  ASTROBOT_PITCH=+50Hz  ASTROBOT_RATE=+25%
LANGS = {
    "ru": {"stt": "ru-RU", "voice": "ru-RU-SvetlanaNeural", "pitch": "+50Hz", "rate": "+25%", "gtts": "ru", "name": "русском"},
    # армянского голоса в Edge TTS сейчас нет: по-армянски Астро отвечает пока только текстом
    "hy": {"stt": "hy-AM", "voice": "hy-AM-HaykNeural", "pitch": "+45Hz", "rate": "+10%", "gtts": None, "name": "армянском"},
    "en": {"stt": "en-US", "voice": "en-US-AnaNeural", "pitch": "+10Hz", "rate": "+5%", "gtts": "en", "name": "английском"},
}

EMOTIONS = ["happy", "angry", "tired", "default", "laugh", "confused", "nervous"]
ACTIONS = ["none", "wave", "dance", "cheer", "no", "yes"]

SYSTEM_PROMPT = """Ты — AstroBot, маленький весёлый робот-компаньон ростом 28 см.
У тебя есть глаза-экран, голова, которая поворачивается и кивает, и две руки.
Ты дружелюбный, любопытный, с чувством юмора, говоришь с детьми и взрослыми.
Отвечай КОРОТКО: 1–2 предложения, как в живом разговоре. Отвечай на {lang} языке.
Отвечай ТОЛЬКО JSON без пояснений, в формате:
{{"say": "что сказать вслух", "emotion": "одно из {emotions}", "action": "одно из {actions}"}}
Подбирай emotion и action по смыслу: привет -> wave, радость -> cheer, танец -> dance,
согласие -> yes, несогласие -> no, шутка -> laugh, непонятно -> confused."""

# ---------------------------------------------------------------- связь с Arduino


class Body:
    """Отправляет команды на Arduino и принимает от него события."""

    def __init__(self, port=None):
        port = port or self.find_port()
        if not port:
            sys.exit("Arduino не найден. Укажите порт: --port COM5 (Windows) или /dev/ttyACM0")
        print(f"[тело] подключаюсь к {port}...")
        self.ser = serial.Serial(port, 115200, timeout=0.1)
        self.lock = threading.Lock()
        self.events = queue.Queue()
        time.sleep(2.5)  # Uno перезагружается при открытии порта
        threading.Thread(target=self._reader, daemon=True).start()

    @staticmethod
    def find_port():
        for p in serial.tools.list_ports.comports():
            d = f"{p.description} {p.manufacturer}".lower()
            if any(k in d for k in ("arduino", "ch340", "ch341", "usb serial", "wch")):
                return p.device
        return None

    def send(self, cmd):
        with self.lock:
            self.ser.write((cmd + "\n").encode())
            self.ser.flush()
        time.sleep(0.02)  # маленькая пауза, чтобы Uno успевал читать

    def _reader(self):
        buf = b""
        while True:
            try:
                buf += self.ser.read(64)
            except serial.SerialException:
                print("[тело] связь с Arduino потеряна")
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode(errors="ignore").strip()
                if line:
                    print(f"[тело] {line}")
                    self.events.put(line)


# ---------------------------------------------------------------- голос


class Voice:
    def __init__(self, lang):
        import pygame
        self.pygame = pygame
        pygame.mixer.init()
        self.voice_name = os.environ.get("ASTROBOT_VOICE", lang["voice"])
        self.pitch = os.environ.get("ASTROBOT_PITCH", lang["pitch"])
        self.rate = os.environ.get("ASTROBOT_RATE", lang["rate"])
        self.gtts_lang = lang["gtts"]
        self.edge_down_until = 0   # если Edge не отвечает — минуту сразу говорим запасным голосом
        print(f"[голос] {self.voice_name} pitch={self.pitch} rate={self.rate}")

    def _edge(self, text, path):
        import edge_tts
        if time.time() < self.edge_down_until:
            return False
        for attempt in range(3):   # сервис Edge иногда рвёт соединение — пробуем ещё раз
            try:
                asyncio.run(edge_tts.Communicate(text, self.voice_name, pitch=self.pitch, rate=self.rate).save(path))
                if os.path.getsize(path) > 0:
                    return True
            except Exception as e:
                print(f"[голос] Edge TTS попытка {attempt + 1}: {type(e).__name__}")
            time.sleep(0.4)
        self.edge_down_until = time.time() + 60
        return False

    def _gtts(self, text, path):
        """Запасной голос (Google). Он женский, поэтому поднимаем тон через ffmpeg, если он есть."""
        if not self.gtts_lang:
            return False
        try:
            from gtts import gTTS
            raw = path + ".raw.mp3"
            gTTS(text, lang=self.gtts_lang).save(raw)
            if shutil.which("ffmpeg"):
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-af",
                                "asetrate=24000*1.32,aresample=24000,atempo=1.05", path], check=True)
                os.remove(raw)
            else:
                os.replace(raw, path)
            print("[голос] говорю запасным голосом (gTTS)")
            return True
        except Exception as e:
            print(f"[голос] gTTS не сработал: {e}")
            return False

    def say(self, text):
        path = os.path.join(tempfile.gettempdir(), f"astrobot_{time.time_ns()}.mp3")
        if not (self._edge(text, path) or self._gtts(text, path)):
            print("[голос] не получилось озвучить, ответ только текстом")
            return
        m = self.pygame.mixer.music
        m.load(path)
        m.play()
        while m.get_busy():
            time.sleep(0.05)
        m.unload()
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- ИИ


class Brain:
    def __init__(self, lang_name):
        self.client = None
        if LLM_BACKEND == "gemini" and os.environ.get("GEMINI_API_KEY"):
            from google import genai
            self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        elif LLM_BACKEND == "claude" and os.environ.get("ANTHROPIC_API_KEY"):
            import anthropic
            self.client = anthropic.Anthropic()
        else:
            print("[мозг] нет ключа ИИ (GEMINI_API_KEY или ANTHROPIC_API_KEY) — разговор отключён, остальное работает")
        if self.client:
            print(f"[мозг] {LLM_BACKEND}, модель {LLM_MODEL}")
        self.system = SYSTEM_PROMPT.format(lang=lang_name, emotions=EMOTIONS, actions=ACTIONS)
        self.history = []

    def reply(self, text):
        if not self.client:
            return {"say": "Мой мозг пока не подключён к интернету.", "emotion": "confused", "action": "none"}
        self.history.append({"role": "user", "content": text})
        self.history = self.history[-10:]  # короткая память: последние 5 обменов
        if LLM_BACKEND == "gemini":
            from google.genai import types
            contents = [
                types.Content(role="model" if m["role"] == "assistant" else "user",
                              parts=[types.Part(text=m["content"])])
                for m in self.history
            ]
            models = LLM_MODEL.split(",")
            for i, model in enumerate(models):   # если модель перегружена — пробуем следующую
                # "размышления" выключаем: иначе ответ ждёт 25+ секунд
                thinking = (types.ThinkingConfig(thinking_budget=0) if model.startswith("gemini-2")
                            else types.ThinkingConfig(thinking_level="minimal"))
                config = types.GenerateContentConfig(
                    system_instruction=self.system, max_output_tokens=1024,
                    response_mime_type="application/json", thinking_config=thinking)
                try:
                    resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                    break
                except Exception as e:
                    if i == len(models) - 1:
                        raise
                    print(f"[мозг] {model} недоступна ({str(e)[:60]}), пробую {models[i + 1]}")
            raw = resp.text or ""
        else:
            resp = self.client.messages.create(
                model=LLM_MODEL, max_tokens=300, system=self.system, messages=self.history
            )
            raw = resp.content[0].text
        self.history.append({"role": "assistant", "content": raw})
        return self.parse(raw)

    @staticmethod
    def parse(raw):
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            data = {}
        say = data.get("say") or raw.strip()
        emotion = data.get("emotion") if data.get("emotion") in EMOTIONS else "happy"
        action = data.get("action") if data.get("action") in ACTIONS else "none"
        return {"say": say, "emotion": emotion, "action": action}


# ---------------------------------------------------------------- зрение


class Eyes(threading.Thread):
    """Ищет лицо на веб-камере: поворачивает голову, здоровается."""

    def __init__(self, body, camera_index=0, mirror=True):
        super().__init__(daemon=True)
        self.body = body
        self.camera_index = camera_index
        self.mirror = mirror
        self.paused = threading.Event()   # на время разговора голова не дёргается
        self.face_seen_at = 0
        self.head_angle = 90
        self.nod_angle = 90

    def run(self):
        import cv2
        cam = cv2.VideoCapture(self.camera_index)
        if not cam.isOpened():
            print("[зрение] камера не найдена, работаю без неё")
            return
        detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        print("[зрение] камера включена")
        last_send = 0
        while True:
            ok, frame = cam.read()
            if not ok:
                time.sleep(0.2)
                continue
            small = cv2.resize(frame, (320, 240))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = detector.detectMultiScale(gray, 1.2, 5, minSize=(40, 40))
            now = time.time()

            if len(faces):
                x, y, w, h = max(faces, key=lambda f: f[2] * f[3])  # ближайшее лицо
                if now - self.face_seen_at > 10:      # человек появился после паузы
                    print("[зрение] вижу человека!")
                    self.body.send("EMO:happy")
                    self.body.send("ANIM:wave")
                self.face_seen_at = now

                if not self.paused.is_set() and now - last_send > 0.25:
                    cx = (x + w / 2) / 320            # 0..1, где лицо по горизонтали
                    if self.mirror:
                        cx = 1 - cx
                    target = 90 + (cx - 0.5) * 80     # 50..130 градусов
                    self.head_angle += (target - self.head_angle) * 0.4   # плавно
                    self.body.send(f"HEAD:{int(self.head_angle)}")
                    cy = (y + h / 2) / 240            # 0..1, где лицо по вертикали
                    nod_target = 90 + (0.5 - cy) * 40  # лицо выше -> голова вверх
                    self.nod_angle += (nod_target - self.nod_angle) * 0.4
                    self.body.send(f"NOD:{int(self.nod_angle)}")
                    last_send = now
            time.sleep(0.05)


# ---------------------------------------------------------------- слух


def listen_loop(body, brain, voice, eyes, lang):
    import speech_recognition as sr

    rec = sr.Recognizer()
    rec.pause_threshold = 0.8
    mic = sr.Microphone()
    with mic as source:
        print("[слух] калибрую шум, помолчите секунду...")
        rec.adjust_for_ambient_noise(source, duration=1)

    in_conversation = False
    print(f'[слух] готов. Скажите: "Астро, привет!" (или просто "Астро")')

    def end_conversation(why):
        nonlocal in_conversation
        in_conversation = False
        print(f"[слух] разговор закончен ({why}). Чтобы начать снова — \"Астро\"")
        body.send("EMO:idle")

    def answer(text):
        if eyes:
            eyes.paused.set()
        body.send("EMO:think")
        try:
            ans = brain.reply(text)
        except Exception as e:  # сеть, ключ, лимиты
            print(f"[мозг] ошибка: {e}")
            ans = {"say": "Ой, у меня что-то с мозгом. Попробуй ещё раз.", "emotion": "confused", "action": "none"}
        print(f"[робот] {ans['say']}  ({ans['emotion']}, {ans['action']})")
        body.send("LOOK:center")
        body.send(f"EMO:{ans['emotion']}")
        if ans["action"] != "none":
            body.send(f"ANIM:{ans['action']}")
        voice.say(ans["say"])
        if eyes:
            eyes.paused.clear()

    while True:
        # касание головы = "я тебя слушаю"
        while not body.events.empty():
            if body.events.get().startswith("TOUCH:head") and not in_conversation:
                in_conversation = True
                print("[слух] коснулись головы — слушаю")

        if in_conversation:
            body.send("EMO:listen")
        with mic as source:
            try:
                # в разговоре ждём начала фразы только FOLLOWUP_WAIT секунд
                audio = rec.listen(source, timeout=FOLLOWUP_WAIT if in_conversation else 5, phrase_time_limit=10)
            except sr.WaitTimeoutError:
                if in_conversation:
                    end_conversation("тишина")
                continue
        try:
            text = rec.recognize_google(audio, language=lang["stt"])
        except sr.UnknownValueError:
            continue
        except sr.RequestError as e:
            print(f"[слух] нет связи с распознаванием: {e}")
            time.sleep(2)
            continue

        low = text.lower()
        called = any(w in low for w in WAKE_WORDS)
        if not called and not in_conversation:
            print(f"[слух] (не мне) {text}")
            continue
        print(f"[человек] {text}")

        # сказали только "Астро" — отзываемся и слушаем дальше
        rest = re.sub(r"[^\w\s]", " ", low)
        for w in WAKE_WORDS:
            rest = rest.replace(w, " ")
        if called and not rest.strip():
            in_conversation = True
            print("[робот] Да?")
            body.send("EMO:happy")
            voice.say("Да?")
            continue

        in_conversation = True
        answer(text)
        if any(re.search(rf"\b{w}\b", low) for w in BYE_WORDS):
            end_conversation("попрощались")


# ---------------------------------------------------------------- ручной режим


def manual_mode(body):
    print("Ручной режим. Примеры: EMO:happy  ANIM:wave  ANIM:yes  HEAD:60  NOD:100  ARM:B:120  AUX:45  J:4:90  (q — выход)")
    while True:
        cmd = input("> ").strip()
        if cmd.lower() in ("q", "quit", "exit"):
            break
        if cmd:
            body.send(cmd)


# ---------------------------------------------------------------- запуск


def main():
    ap = argparse.ArgumentParser(description="AstroBot brain")
    ap.add_argument("--port", help="порт Arduino, напр. COM5 или /dev/ttyACM0")
    ap.add_argument("--lang", default="ru", choices=LANGS.keys())
    ap.add_argument("--manual", action="store_true", help="только ручные команды")
    ap.add_argument("--no-camera", action="store_true")
    ap.add_argument("--camera", type=int, default=0, help="номер камеры (0 — встроенная)")
    ap.add_argument("--no-mirror", action="store_true", help="если голова поворачивается не в ту сторону")
    args = ap.parse_args()

    body = Body(args.port)
    if args.manual:
        manual_mode(body)
        return

    lang = LANGS[args.lang]
    eyes = None
    if not args.no_camera:
        eyes = Eyes(body, args.camera, mirror=not args.no_mirror)
        eyes.start()

    voice = Voice(lang)
    brain = Brain(lang["name"])
    body.send("EMO:wake")
    body.send("ANIM:wave")
    try:
        listen_loop(body, brain, voice, eyes, lang)
    except KeyboardInterrupt:
        body.send("EMO:sleep")
        print("\nПока!")


if __name__ == "__main__":
    main()
