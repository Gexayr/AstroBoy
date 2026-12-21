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

# Обращение к роботу. Распознавание часто слышит "Астро" как "Астра", "остро", "astra", "Աստր..." —
# поэтому ловим похожие варианты на всех трёх языках. Свои слова можно добавить в .env:
#   ASTROBOT_WAKE=робот,малыш
_RU = r"(?:[аоэе]|ау|ав|оу)?стр[оаыуеэё]?(?:бот)?с?"          # астро, остра, стработ, астробот, аустро...
_EN = r"(?:[aoe]|au|ou|ah|oh)?str[oauye]?(?:bot)?s?"         # astro, ostra, stra, astrabot, strabot...
_HY = r"(?:[աօո]|ա[ու])?ս[տթ][րռ][ոաօը]?(?:բոտ)?"             # Աստրո, Օստրա, Ստրա, Աստրոբոտ...
_GREET = r"(?:привет|прив|хай|хей|эй|хэй|hi|hey|hello|hallo|hay|барев|бари|barev|bari|բարև|բարեւ|բարի|հայ|հեյ)"
WAKE_RE = re.compile(
    rf"\b(?:{_RU}|{_EN})\b|(?<![\w])(?:{_HY})(?![\w])|\bastro\w*|astrobot|астробот\w*|աստր\w*|աստրոբոտ\w*"
    # приветствие + похожее на имя слово: "Hi Austin", "Hey Asteroid", "Барев аст", "Բարեւ Աստ..."
    + rf"|\b{_GREET}[\s,!.]+(?:[аоa]с?ст|[aoau]u?st|остр|аустр|аст|ast|աստ|ասթ|օստ|ստր)\w*"
    + "".join(rf"|\b{re.escape(w.strip().lower())}\b"
              for w in os.environ.get("ASTROBOT_WAKE", "").split(",") if w.strip()),
    re.I)
# Разговор как с умной колонкой: один раз "Астро" — и дальше говорите без него.
# Если после ответа робота молчать FOLLOWUP_WAIT секунд — разговор закончен, снова нужно "Астро".
FOLLOWUP_WAIT = float(os.environ.get("ASTROBOT_FOLLOWUP", "3"))
PHRASE_LIMIT = 30             # сек: самая длинная фраза за один раз
EDGE_TIMEOUT = 3.0            # сек: сколько ждать основной голос
BYE_WORDS = ["пока", "хватит", "стоп", "до свидания", "bye", "stop", "ցտեսություն"]
LLM_BACKEND = os.environ.get("ASTROBOT_LLM", "gemini" if os.environ.get("GEMINI_API_KEY") else "claude")
LLM_MODEL = os.environ.get("ASTROBOT_MODEL", "gemini-2.5-flash,gemini-3.5-flash-lite" if LLM_BACKEND == "gemini" else "claude-haiku-5-5")

# Астро понимает 3 языка и отвечает на том, на котором с ним заговорили.
# Голос: женский, поднятый по тону + быстрее = тонкий детский голос робота.
# Тоньше/толще: pitch (+0Hz обычный, +70Hz совсем тонкий), скорость: rate.
# Армянского голоса нет ни в Edge, ни в Google — для него офлайн-голос Piper (скачивает setup.sh в models/).
LANGS = {
    "ru": {"stt": "ru-RU", "voice": "ru-RU-SvetlanaNeural", "pitch": "+50Hz", "rate": "+25%", "gtts": "ru",
           "name": "русский", "yes": "Да?"},
    "en": {"stt": "en-US", "voice": "en-US-AnaNeural", "pitch": "+20Hz", "rate": "+15%", "gtts": "en",
           "name": "английский", "yes": "Yes?"},
    "hy": {"stt": "hy-AM", "voice": None, "pitch": "+50Hz", "rate": "+25%", "gtts": None,
           "piper": os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "hy_AM-gor-medium.onnx"),
           "name": "армянский", "yes": "Այո՞"},
}

EMOTIONS = ["happy", "angry", "tired", "default", "laugh", "confused", "nervous"]
ACTIONS = ["none", "wave", "dance", "cheer", "no", "yes",
           "look_left", "look_right", "look_up", "look_down", "look_center", "search"]
# как действие превращается в команды для Arduino (ANIM — жест, остальное — поза головы)
ACTION_CMDS = {
    "look_left": ["HEAD:150", "LOOK:left"],
    "look_right": ["HEAD:30", "LOOK:right"],
    "look_up": ["NOD:120", "LOOK:up"],
    "look_down": ["NOD:65", "LOOK:down"],
    "look_center": ["HEAD:90", "NOD:90", "LOOK:center"],
}

SYSTEM_PROMPT = """Ты — AstroBot, маленький весёлый робот-компаньон ростом 28 см.
У тебя есть глаза-экран, голова, которая поворачивается и кивает, и две руки.
Ты дружелюбный, любопытный, с чувством юмора, говоришь с детьми и взрослыми.
Ты говоришь на трёх языках: русском (ru), английском (en) и армянском (hy).
ВСЕГДА отвечай на том языке, на котором к тебе обратились (армянский — армянскими буквами).
Отвечай КОРОТКО: 1–2 предложения, как в живом разговоре.
Отвечай ТОЛЬКО JSON без пояснений, в формате:
{{"say": "что сказать вслух", "lang": "ru|en|hy", "emotion": "одно из {emotions}", "action": "одно из {actions}"}}
Подбирай emotion и action по смыслу: привет -> wave, радость -> cheer, танец -> dance,
согласие -> yes, несогласие -> no, шутка -> laugh, непонятно -> confused.
Просят повернуть голову или посмотреть куда-то -> look_left / look_right / look_up / look_down / look_center
(если сторона не сказана — выбери сам).
Просят найти их / поискать / "где я?" / "посмотри на меня" -> search."""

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
    """Говорит на языке ответа: ru/en — Edge TTS (запасной gTTS), hy — офлайн-модель Meta MMS."""

    def __init__(self):
        import pygame
        self.pygame = pygame
        pygame.mixer.init()
        self.edge_down_until = 0   # если Edge не отвечает — минуту сразу говорим запасным голосом
        self.offline = {}          # загруженные офлайн-голоса (грузятся при первом использовании)
        for code, l in LANGS.items():
            print(f"[голос] {code}: {l['voice'] or l.get('piper')} pitch={l['pitch']} rate={l['rate']}")

    def _edge(self, text, l, path):
        import edge_tts
        if not l["voice"] or time.time() < self.edge_down_until:
            return False
        # Edge иногда "висит" по 10+ секунд и рвёт соединение — ждём не дольше EDGE_TIMEOUT,
        # а потом 5 минут сразу говорим запасным голосом
        comm = edge_tts.Communicate(text, l["voice"], pitch=l["pitch"], rate=l["rate"])
        try:
            asyncio.run(asyncio.wait_for(comm.save(path), EDGE_TIMEOUT))
            if os.path.getsize(path) > 0:
                return True
        except Exception as e:
            print(f"[голос] Edge TTS не ответил ({type(e).__name__}), 5 минут говорю запасным голосом")
        self.edge_down_until = time.time() + 300
        return False

    @staticmethod
    def _pitch_up(src, dst, rate, factor):
        """Тоньше и быстрее через ffmpeg (если его нет — как есть). rate — частота исходника."""
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-af",
                            f"asetrate={rate}*{factor},aresample=24000,atempo=1.05", dst], check=True)
            os.remove(src)
        else:
            os.replace(src, dst)

    def _gtts(self, text, l, path):
        """Запасной голос (Google), поднимаем тон."""
        if not l["gtts"]:
            return False
        try:
            from gtts import gTTS
            raw = path + ".raw.mp3"
            gTTS(text, lang=l["gtts"]).save(raw)
            self._pitch_up(raw, path, 24000, 1.32)
            print("[голос] говорю запасным голосом (gTTS)")
            return True
        except Exception as e:
            print(f"[голос] gTTS не сработал: {e}")
            return False

    def _piper(self, text, l, path):
        """Армянский: офлайн-голос Piper (models/hy_AM-gor-medium.onnx), голос мужской — поднимаем тон."""
        model = l.get("piper")
        if not model or not os.path.exists(model):
            return False
        try:
            import wave
            from piper import PiperVoice
            if model not in self.offline:
                self.offline[model] = PiperVoice.load(model)
            v = self.offline[model]
            raw = path + ".raw.wav"
            with wave.open(raw, "wb") as w:
                v.synthesize_wav(text, w)
            self._pitch_up(raw, path, v.config.sample_rate, 1.4)
            return True
        except Exception as e:
            print(f"[голос] армянский голос не сработал: {e}")
            return False

    def say(self, text, lang="ru"):
        l = LANGS.get(lang, LANGS["ru"])
        path = os.path.join(tempfile.gettempdir(), f"astrobot_{time.time_ns()}.mp3")
        if not (self._edge(text, l, path) or self._gtts(text, l, path) or self._piper(text, l, path)):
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
    def __init__(self):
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
        self.system = SYSTEM_PROMPT.format(emotions=EMOTIONS, actions=ACTIONS)
        self.history = []

    def reply(self, text):
        if not self.client:
            return {"say": "Мой мозг пока не подключён к интернету.", "lang": "ru", "emotion": "confused", "action": "none"}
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
        lang = data.get("lang") if data.get("lang") in LANGS else detect_lang(say)
        return {"say": say, "lang": lang, "emotion": emotion, "action": action}


def detect_lang(text):
    """По буквам: армянские -> hy, кириллица -> ru, иначе en."""
    if re.search(r"[\u0531-\u058F]", text):
        return "hy"
    if re.search(r"[а-яА-ЯёЁ]", text):
        return "ru"
    return "en"


# ---------------------------------------------------------------- зрение


class Eyes(threading.Thread):
    """Голова и камера: ищет человека поворотом шеи, следит за лицом, здоровается.

    Шея не крутится всё время: поиск = один проход от -60° до +60° (HEAD 30..150),
    не нашёл — смотрит прямо и ждёт. Снова ищет только по просьбе ("найди меня").
    Камера необязательна: без неё поиск — просто "оглядывается" и смотрит прямо.
    """

    SEARCH_FROM, SEARCH_TO = 30, 150   # 90 ± 60°
    SEARCH_STEP, SEARCH_PAUSE = 10, 0.3
    LOST_AFTER = 5                     # сек без лица -> голова в центр

    def __init__(self, body, camera_index=0, mirror=True, use_camera=True):
        super().__init__(daemon=True)
        self.body = body
        self.camera_index = camera_index
        self.mirror = mirror
        self.use_camera = use_camera
        self.paused = threading.Event()      # на время разговора голова не дёргается
        self.search_req = threading.Event()  # попросили поискать человека
        self.face_seen_at = 0
        self.head_angle = 90
        self.nod_angle = 90
        self.cam = self.detector = None

    def search(self):
        self.search_req.set()

    def _open_camera(self):
        if not self.use_camera:
            return
        import cv2
        cam = cv2.VideoCapture(self.camera_index)
        if not cam.isOpened():
            print("[зрение] камера не найдена, работаю без неё (поиск — просто оглядывается)")
            return
        self.cam = cam
        self.detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        print("[зрение] камера включена")

    def _find_face(self):
        """Самое большое лицо на кадре: (x, y, w, h) в кадре 320x240, или None."""
        import cv2
        ok, frame = self.cam.read()
        if not ok:
            return None
        gray = cv2.cvtColor(cv2.resize(frame, (320, 240)), cv2.COLOR_BGR2GRAY)
        faces = self.detector.detectMultiScale(gray, 1.2, 5, minSize=(40, 40))
        return max(faces, key=lambda f: f[2] * f[3]) if len(faces) else None

    def _look(self, angle):
        self.head_angle = angle
        self.body.send(f"HEAD:{int(angle)}")

    def _greet(self):
        print("[зрение] вижу человека!")
        self.body.send("EMO:happy")
        self.body.send("ANIM:wave")
        self.face_seen_at = time.time()

    def _do_search(self):
        print("[голова] ищу человека: -60°..+60°")
        self.body.send("LOOK:center")
        a, b, st = self.SEARCH_FROM, self.SEARCH_TO, self.SEARCH_STEP
        path = list(range(90, b + 1, st)) + list(range(b, a - 1, -st)) + list(range(a, 91, st))
        for angle in path:
            self._look(angle)
            time.sleep(self.SEARCH_PAUSE)
            if self.cam is not None and self._find_face() is not None:
                print(f"[голова] нашёл на {angle}°")
                self._greet()
                return
        print("[голова] никого не нашёл — смотрю прямо")
        self._look(90)

    def run(self):
        self._open_camera()
        last_send = 0
        while True:
            if self.search_req.is_set():
                self.search_req.clear()
                self._do_search()
                continue
            if self.cam is None:
                time.sleep(0.1)
                continue

            face = self._find_face()
            now = time.time()
            if face is None:
                # потеряли человека — не крутимся, а спокойно смотрим прямо
                if self.face_seen_at and now - self.face_seen_at > self.LOST_AFTER and self.head_angle != 90:
                    print("[голова] человек ушёл — смотрю прямо")
                    self._look(90)
                time.sleep(0.05)
                continue

            x, y, w, h = face
            if now - self.face_seen_at > 10:      # человек появился после паузы
                self._greet()
            self.face_seen_at = now

            if not self.paused.is_set() and now - last_send > 0.25:
                cx = (x + w / 2) / 320            # 0..1, где лицо по горизонтали
                if self.mirror:
                    cx = 1 - cx
                target = 90 + (cx - 0.5) * 80     # 50..130 градусов
                self._look(self.head_angle + (target - self.head_angle) * 0.4)   # плавно
                cy = (y + h / 2) / 240            # 0..1, где лицо по вертикали
                nod_target = 90 + (0.5 - cy) * 40  # лицо выше -> голова вверх
                self.nod_angle += (nod_target - self.nod_angle) * 0.4
                self.body.send(f"NOD:{int(self.nod_angle)}")
                last_send = now
            time.sleep(0.05)


# ---------------------------------------------------------------- слух


def recognize_any(rec, audio, main_lang):
    """Распознаём сразу на всех языках (параллельно) и берём самый уверенный вариант."""
    import concurrent.futures
    import speech_recognition as sr

    def one(code):
        try:
            res = rec.recognize_google(audio, language=LANGS[code]["stt"], show_all=True)
        except sr.UnknownValueError:   # ничего не разобрал на этом языке
            return code, "", -1
        except sr.RequestError as e:
            print(f"[слух] нет связи с распознаванием: {e}")
            return code, "", -1
        if not isinstance(res, dict) or not res or not res.get("alternative"):
            return code, "", -1
        alt = res["alternative"][0]
        text = alt.get("transcript", "")
        conf = alt.get("confidence", 0.5)   # Google не всегда даёт уверенность
        # текст должен быть "своими" буквами: иначе это чужой язык, записанный транслитом
        if detect_lang(text) != code and not (code == "en" and detect_lang(text) == "en"):
            conf -= 0.5
        if code == main_lang:
            conf += 0.05                     # при равенстве — основной язык
        return code, text, conf

    with concurrent.futures.ThreadPoolExecutor(len(LANGS)) as ex:
        results = [r for r in ex.map(one, LANGS) if r[1]]
    if not results:
        return "", main_lang
    # если в каком-то из вариантов слышно "Астро" — берём лучший из таких вариантов,
    # даже если другой язык был "увереннее" (короткое имя легко спутать)
    called = [r for r in results if WAKE_RE.search(r[1])]
    code, text, conf = max(called or results, key=lambda r: r[2])
    return text, code


def listen_loop(body, brain, voice, eyes, lang):
    import speech_recognition as sr

    rec = sr.Recognizer()
    # Сколько тишины = фраза закончилась. Слишком мало — длинная фраза режется на первой паузе
    # ("Астро, расскажи... [вдох] ...про космос" -> слышит только "Астро, расскажи").
    rec.pause_threshold = float(os.environ.get("ASTROBOT_PAUSE", "1.2"))
    rec.non_speaking_duration = 0.5
    rec.dynamic_energy_threshold = False   # порог громкости не "уползает" вверх во время разговора
    mic = sr.Microphone()
    source = mic.__enter__()   # микрофон открываем один раз: переоткрытие на каждую фразу — лишние задержки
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
        print(f"[робот:{ans['lang']}] {ans['say']}  ({ans['emotion']}, {ans['action']})")
        body.send(f"EMO:{ans['emotion']}")
        if ans["action"] == "search":
            if eyes:
                eyes.search()
        elif ans["action"] in ACTION_CMDS:
            for cmd in ACTION_CMDS[ans["action"]]:
                body.send(cmd)
        elif ans["action"] != "none":
            body.send("LOOK:center")
            body.send(f"ANIM:{ans['action']}")
        voice.say(ans["say"], ans["lang"])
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
        try:   # выбрасываем звук, накопившийся пока робот говорил (чтобы не слышал сам себя)
            st = source.stream.pyaudio_stream
            while st.get_read_available() >= source.CHUNK:
                st.read(source.CHUNK, exception_on_overflow=False)
        except Exception:
            pass
        try:
            # в разговоре ждём начала фразы только FOLLOWUP_WAIT секунд
            audio = rec.listen(source, timeout=FOLLOWUP_WAIT if in_conversation else 5, phrase_time_limit=PHRASE_LIMIT)
        except sr.WaitTimeoutError:
            if in_conversation:
                end_conversation("тишина")
            continue
        text, heard_lang = recognize_any(rec, audio, lang)
        if not text:
            continue

        low = text.lower()
        called = bool(WAKE_RE.search(low))
        if not called and not in_conversation:
            print(f"[слух] (не мне) {text}")
            continue
        print(f"[человек:{heard_lang}] {text}")

        # сказали только "Астро" — отзываемся "Да?" и слушаем; "Привет, Астро" — здоровается в ответ (через ИИ)
        rest = re.sub(r"[^\w\s]", " ", WAKE_RE.sub(" ", low))
        if called and not rest.strip():
            in_conversation = True
            yes = LANGS[heard_lang]["yes"]
            print(f"[робот] {yes}")
            body.send("EMO:happy")
            voice.say(yes, heard_lang)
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
    ap.add_argument("--lang", default="ru", choices=LANGS.keys(), help="основной язык (понимает все три)")
    ap.add_argument("--manual", action="store_true", help="только ручные команды")
    ap.add_argument("--no-camera", action="store_true")
    ap.add_argument("--camera", type=int, default=0, help="номер камеры (0 — встроенная)")
    ap.add_argument("--no-mirror", action="store_true", help="если голова поворачивается не в ту сторону")
    args = ap.parse_args()

    body = Body(args.port)
    if args.manual:
        manual_mode(body)
        return

    lang = args.lang
    eyes = Eyes(body, args.camera, mirror=not args.no_mirror, use_camera=not args.no_camera)
    eyes.start()

    voice = Voice()
    brain = Brain()
    body.send("EMO:wake")
    eyes.search()   # при старте один раз ищет человека, потом смотрит прямо
    try:
        listen_loop(body, brain, voice, eyes, lang)
    except KeyboardInterrupt:
        body.send("EMO:sleep")
        print("\nПока!")


if __name__ == "__main__":
    main()
