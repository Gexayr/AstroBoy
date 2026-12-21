// =====================================================================
//  AstroBot — прошивка "тела" для Arduino Uno (этап 1, 5 серво)
//
//  Что делает:
//   - живые глаза на OLED 128x64 (библиотека FluxGarage RoboEyes)
//   - 5 серв: шея (поворот), шея (кивок), левое плечо, правое плечо,
//     5-я свободная (AUX: локоть, талия — что поставите)
//   - 2 сенсора касания TTP223 (голова, живот)
//   - принимает команды от ноутбука по USB (115200 бод, строка + '\n')
//   - сам по себе: моргает, оглядывается, радуется касанию, засыпает
//
//  Экран: OLED 128x64 (живые глаза) ИЛИ временно LCD 16x2 с I2C-платой (лицо-смайлик).
//   Прошивка сама находит, какой подключён: OLED 0x3C, LCD 0x27 или 0x3F. Провода у обоих одинаковые.
//
//  Библиотеки (Arduino IDE -> Менеджер библиотек):
//   - Adafruit SSD1306   (поставит и Adafruit GFX)
//   - LiquidCrystal I2C  (Frank de Brabander)
//   - FluxGarage RoboEyes
//   - Servo (уже встроена)
//
//  Подключение:
//   OLED или LCD 16x2 I2C:  VCC->5V, GND->GND, SDA->A4, SCL->A5
//   Серва шеи         сигнал -> D9
//   Серва левого плеча сигнал -> D10
//   Серва правого плеча сигнал -> D11
//   Серва кивка головы  сигнал -> D6
//   Серва AUX (5-я)     сигнал -> D5
//   Питание серв: ОТДЕЛЬНЫЙ блок 5В 3А (на 5 серв лучше 4-5А) (+ конденсатор 1000 мкФ),
//                 GND блока ОБЯЗАТЕЛЬНО соединить с GND Arduino!
//   TTP223 (голова) VCC->5V, GND->GND, SIG->D2
//   TTP223 (живот)  VCC->5V, GND->GND, SIG->D3
//
//  Команды (от ноутбука):
//   EMO:happy|angry|tired|default|laugh|confused|nervous|sleep|wake|listen|think|idle
//   LOOK:left|right|up|down|center
//   HEAD:<0..180>            90 = прямо
//   NOD:<0..180>             90 = прямо, меньше = вниз, больше = вверх
//   AUX:<0..180>             5-я серва
//   J:<0..4>:<0..180>        любая серва по номеру (0 шея,1 L,2 R,3 кивок,4 AUX) — для калибровки
//   ARM:L:<0..180> / ARM:R:<0..180> / ARM:B:<0..180>   0 = рука опущена, 180 = вверх
//   ANIM:wave|dance|cheer|no|yes
//   SPEED:<1..5>             скорость движения серв
//   PING                     -> ответ PONG
//  События (Arduino -> ноутбук):
//   READY, TOUCH:head, TOUCH:body, PONG, ERR:<команда>
// =====================================================================

#include <Wire.h>
#include <Servo.h>
#include <Adafruit_SSD1306.h>
#include <LiquidCrystal_I2C.h>
#include <FluxGarage_RoboEyes.h>   // подключать последней: она объявляет N, E, S, W, DEFAULT...

// ---------- Настройки, которые подгоняются под вашу механику ----------
const byte PIN_HEAD   = 9;
const byte PIN_ARM_L  = 10;
const byte PIN_ARM_R  = 11;
const byte PIN_NOD    = 6;
const byte PIN_AUX    = 5;
const byte PIN_TOUCH_HEAD = 2;
const byte PIN_TOUCH_BODY = 3;

// Пределы углов (в "логических" градусах), чтобы серва не упиралась в корпус
const int HEAD_MIN = 30,  HEAD_MAX = 150, HEAD_CENTER = 90;
const int ARM_MIN  = 0,   ARM_MAX  = 170;
const int NOD_MIN  = 60,  NOD_MAX  = 120, NOD_CENTER = 90;
const int AUX_MIN  = 0,   AUX_MAX  = 180, AUX_REST = 90;
// Если серва стоит "зеркально" и рука идёт не туда — поменяйте true/false
const bool ARM_L_INVERT = false;
const bool ARM_R_INVERT = true;
const bool NOD_INVERT   = false;   // если голова кивает наоборот
const bool AUX_INVERT   = false;

// Через сколько без активности робот устаёт и засыпает (мс)
const unsigned long TIRED_AFTER = 60000UL;
const unsigned long SLEEP_AFTER = 180000UL;
// Сколько держится временная эмоция (радость, злость...) (мс)
const unsigned long MOOD_HOLD = 6000UL;

// ---------- Дисплей и глаза ----------
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64
Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
RoboEyes<Adafruit_SSD1306> roboEyes(display);

// ---------- Временный экран LCD 16x2: лицо из символов ----------
LiquidCrystal_I2C* lcd = nullptr;
enum Face { F_DEFAULT, F_HAPPY, F_LAUGH, F_ANGRY, F_TIRED, F_CONFUSED, F_NERVOUS, F_LISTEN, F_THINK, F_SLEEP };
byte lcdFace = F_DEFAULT;
char lcdLook = 'c';               // l, r, u, d, c — куда смотрит
bool lcdDirty = true;
unsigned long lcdBlinkUntil = 0, lcdNextBlink = 0;

// ---------- Сервы ----------
const byte NUM_JOINTS = 5;
Servo servos[NUM_JOINTS];

struct Joint {
  byte pin;
  byte cur;      // текущий логический угол
  byte target;   // куда едем
  byte minA, maxA;
  bool invert;
};

Joint joints[NUM_JOINTS] = {
  { PIN_HEAD,  HEAD_CENTER, HEAD_CENTER, HEAD_MIN, HEAD_MAX, false },
  { PIN_ARM_L, 0, 0, ARM_MIN, ARM_MAX, ARM_L_INVERT },
  { PIN_ARM_R, 0, 0, ARM_MIN, ARM_MAX, ARM_R_INVERT },
  { PIN_NOD,   NOD_CENTER, NOD_CENTER, NOD_MIN, NOD_MAX, NOD_INVERT },
  { PIN_AUX,   AUX_REST, AUX_REST, AUX_MIN, AUX_MAX, AUX_INVERT },
};
enum { J_HEAD = 0, J_ARM_L = 1, J_ARM_R = 2, J_NOD = 3, J_AUX = 4 };

byte moveSpeed = 2;                 // градусов за шаг
const unsigned long MOVE_TICK = 15; // мс между шагами
unsigned long lastMoveTick = 0;

// ---------- Анимации тела ----------
enum Anim { A_NONE, A_WAVE, A_DANCE, A_CHEER, A_NO, A_YES };
Anim anim = A_NONE;
byte animStep = 0;
unsigned long animNext = 0;

// ---------- Состояние ----------
char cmdBuf[24];
byte cmdLen = 0;
unsigned long lastActivity = 0;
unsigned long moodUntil = 0;     // 0 = эмоция постоянная
bool hasOled = false;
bool i2cFound(byte addr) { Wire.beginTransmission(addr); return Wire.endTransmission() == 0; }
bool isSleeping = false;
bool isTired = false;
bool lastTouchHead = false, lastTouchBody = false;
unsigned long lastTouchTime = 0;

// =====================================================================

void setTarget(byte j, int angle) {
  joints[j].target = constrain(angle, joints[j].minA, joints[j].maxA);
}

void writeJoint(byte j) {
  int a = joints[j].cur;
  servos[j].write(joints[j].invert ? 180 - a : a);
}

void moveTick() {
  if (millis() - lastMoveTick < MOVE_TICK) return;
  lastMoveTick = millis();
  for (byte j = 0; j < NUM_JOINTS; j++) {
    int diff = (int)joints[j].target - (int)joints[j].cur;
    if (diff == 0) continue;
    int step = min((int)moveSpeed, abs(diff));
    joints[j].cur += (diff > 0) ? step : -step;
    writeJoint(j);
  }
}

void restPose() {
  setTarget(J_HEAD, HEAD_CENTER);
  setTarget(J_ARM_L, 0);
  setTarget(J_ARM_R, 0);
  setTarget(J_NOD, NOD_CENTER);
}

void startAnim(Anim a) {
  anim = a;
  animStep = 0;
  animNext = 0;
}

// Каждая анимация — последовательность поз с паузами
void animTick() {
  if (anim == A_NONE || millis() < animNext) return;
  unsigned long wait = 300;
  bool done = false;

  switch (anim) {
    case A_WAVE:            // правая рука вверх и машет
      if (animStep == 0)      { setTarget(J_ARM_R, 160); setTarget(J_NOD, 100); wait = 500; }
      else if (animStep <= 6) { setTarget(J_ARM_R, (animStep % 2) ? 120 : 160); wait = 250; }
      else done = true;
      break;

    case A_DANCE:           // руки по очереди + голова влево-вправо
      if (animStep < 8) {
        bool odd = animStep % 2;
        setTarget(J_ARM_L, odd ? 150 : 20);
        setTarget(J_ARM_R, odd ? 20 : 150);
        setTarget(J_HEAD, odd ? 65 : 115);
        setTarget(J_NOD, odd ? 80 : 100);
        wait = 350;
      } else done = true;
      break;

    case A_CHEER:           // обе руки вверх-вниз
      if (animStep < 4) {
        int a = (animStep % 2) ? 60 : 165;
        setTarget(J_ARM_L, a);
        setTarget(J_ARM_R, a);
        setTarget(J_NOD, 105);
        wait = 300;
      } else done = true;
      break;

    case A_NO:              // мотает головой "нет"
      if (animStep < 6) { setTarget(J_HEAD, (animStep % 2) ? 115 : 65); wait = 200; }
      else done = true;
      break;

    case A_YES:             // кивает "да"
      if (animStep < 6) { setTarget(J_NOD, (animStep % 2) ? 100 : 72); wait = 220; }
      else done = true;
      break;

    default: done = true;
  }

  if (done) { anim = A_NONE; restPose(); return; }
  animStep++;
  animNext = millis() + wait;
}

// ---------- LCD: рисуем лицо ----------
void lcdSetFace(byte f) { lcdFace = f; lcdDirty = true; }

void lcdDraw() {
  // глаза и подпись для каждой эмоции (только ASCII — в LCD нет кириллицы)
  const char* eyes; const char* label;
  bool blink = millis() < lcdBlinkUntil && lcdFace != F_SLEEP;
  switch (lcdFace) {
    case F_HAPPY:    eyes = "^   ^"; label = "happy"; break;
    case F_LAUGH:    eyes = ">   <"; label = "ha-ha!"; break;
    case F_ANGRY:    eyes = "\\   /"; label = "grrr"; break;
    case F_TIRED:    eyes = "-   -"; label = "tired"; break;
    case F_CONFUSED: eyes = "o   O"; label = "hmm?"; break;
    case F_NERVOUS:  eyes = "O   O"; label = "oops..."; break;
    case F_LISTEN:   eyes = "O   O"; label = "listening"; break;
    case F_THINK:    eyes = "o   o"; label = "thinking..."; break;
    case F_SLEEP:    eyes = "-   -"; label = "zzz"; break;
    default:         eyes = "O   O"; label = ""; break;
  }
  if (blink) eyes = "-   -";
  // куда смотрит: лицо сдвигается по экрану
  byte col = 5;
  if (lcdLook == 'l') col = 1; else if (lcdLook == 'r') col = 10;
  byte row = (lcdLook == 'd') ? 1 : 0;
  lcd->clear();
  lcd->setCursor(col, row);
  lcd->print(eyes);
  lcd->setCursor(0, row ? 0 : 1);
  lcd->print(F("AstroBot "));
  lcd->print(label);
}

void lcdTick() {
  if (!lcd) return;
  unsigned long now = millis();
  if (now > lcdNextBlink && lcdFace != F_SLEEP) {   // моргаем раз в 3–6 сек
    lcdBlinkUntil = now + 150;
    lcdNextBlink = now + 3000 + random(3000);
    lcdDirty = true;
  }
  static bool wasBlink = false;
  bool isBlink = now < lcdBlinkUntil;
  if (wasBlink != isBlink) { wasBlink = isBlink; lcdDirty = true; }
  if (lcdDirty) { lcdDirty = false; lcdDraw(); }
}

// ---------- Эмоции глаз ----------
void eyesAwake() {
  roboEyes.open();
  roboEyes.setAutoblinker(ON, 3, 2);
  roboEyes.setIdleMode(ON, 2, 2);
  isSleeping = false;
}

void setEmotionRam(const char* e);
void setEmotion(const __FlashStringHelper* e) {
  char buf[12];
  strncpy_P(buf, (const char*)e, sizeof(buf));
  buf[sizeof(buf) - 1] = 0;
  setEmotionRam(buf);
}

void setEmotionRam(const char* e) {
  bool transient = false;
  roboEyes.setSweat(OFF);
  roboEyes.setCuriosity(OFF);
  if (isSleeping && strcmp_P(e, PSTR("sleep")) != 0) eyesAwake();
  isTired = false;

  if      (!strcmp_P(e, PSTR("happy")))    { lcdSetFace(F_HAPPY); roboEyes.setMood(HAPPY); transient = true; }
  else if (!strcmp_P(e, PSTR("angry")))    { lcdSetFace(F_ANGRY); roboEyes.setMood(ANGRY); transient = true; }
  else if (!strcmp_P(e, PSTR("tired")))    { lcdSetFace(F_TIRED); roboEyes.setMood(TIRED); }
  else if (!strcmp_P(e, PSTR("default")))  { lcdSetFace(F_DEFAULT); roboEyes.setMood(DEFAULT); }
  else if (!strcmp_P(e, PSTR("laugh")))    { lcdSetFace(F_LAUGH); roboEyes.setMood(HAPPY); roboEyes.anim_laugh(); transient = true; }
  else if (!strcmp_P(e, PSTR("confused"))) { lcdSetFace(F_CONFUSED); roboEyes.setMood(DEFAULT); roboEyes.anim_confused(); transient = true; }
  else if (!strcmp_P(e, PSTR("nervous")))  { lcdSetFace(F_NERVOUS); roboEyes.setMood(DEFAULT); roboEyes.setSweat(ON); transient = true; }
  else if (!strcmp_P(e, PSTR("listen")))   { lcdSetFace(F_LISTEN); roboEyes.setMood(DEFAULT); roboEyes.setIdleMode(OFF);
                                     roboEyes.setPosition(DEFAULT); roboEyes.setCuriosity(ON); }
  else if (!strcmp_P(e, PSTR("think")))    { lcdSetFace(F_THINK); roboEyes.setIdleMode(OFF); roboEyes.setPosition(NE); }
  else if (!strcmp_P(e, PSTR("idle")))     { lcdSetFace(F_DEFAULT); roboEyes.setMood(DEFAULT); roboEyes.setIdleMode(ON, 2, 2); }
  else if (!strcmp_P(e, PSTR("wake")))     { lcdSetFace(F_DEFAULT); eyesAwake(); roboEyes.setMood(DEFAULT); }
  else if (!strcmp_P(e, PSTR("sleep")))    { lcdSetFace(F_SLEEP); roboEyes.setMood(TIRED); roboEyes.setAutoblinker(OFF);
                                     roboEyes.setIdleMode(OFF); roboEyes.close(); isSleeping = true; }
  else { Serial.print(F("ERR:EMO:")); Serial.println(e); return; }

  moodUntil = transient ? millis() + MOOD_HOLD : 0;
}

void setLook(const char* d) {
  roboEyes.setIdleMode(OFF);
  lcdLook = d[0] == 'l' || d[0] == 'r' || d[0] == 'u' || d[0] == 'd' ? d[0] : 'c';
  lcdDirty = true;
  if      (!strcmp_P(d, PSTR("left")))   roboEyes.setPosition(W);
  else if (!strcmp_P(d, PSTR("right")))  roboEyes.setPosition(E);
  else if (!strcmp_P(d, PSTR("up")))     roboEyes.setPosition(N);
  else if (!strcmp_P(d, PSTR("down")))   roboEyes.setPosition(S);
  else { roboEyes.setPosition(DEFAULT); roboEyes.setIdleMode(ON, 2, 2); }
}

// ---------- Разбор команд ----------
void handleCommand(char* c) {
  lastActivity = millis();
  // любая команда = рядом кто-то есть: просыпаемся / перестаём скучать
  if (isSleeping && strncmp_P(c, PSTR("EMO:"), 4) != 0) setEmotion(F("wake"));
  else if (isTired) { roboEyes.setMood(DEFAULT); lcdSetFace(F_DEFAULT); isTired = false; }

  if (!strncmp_P(c, PSTR("EMO:"), 4))        setEmotionRam(c + 4);
  else if (!strncmp_P(c, PSTR("LOOK:"), 5))  setLook(c + 5);
  else if (!strncmp_P(c, PSTR("HEAD:"), 5))  { if (anim == A_NONE) setTarget(J_HEAD, atoi(c + 5)); }
  else if (!strncmp_P(c, PSTR("NOD:"), 4))   { if (anim == A_NONE) setTarget(J_NOD, atoi(c + 4)); }
  else if (!strncmp_P(c, PSTR("AUX:"), 4))   setTarget(J_AUX, atoi(c + 4));
  else if (c[0] == 'J' && c[1] == ':' && c[3] == ':' && c[2] >= '0' && c[2] < '0' + NUM_JOINTS) {
    anim = A_NONE;
    setTarget(c[2] - '0', atoi(c + 4));
  }
  else if (!strncmp_P(c, PSTR("ARM:"), 4)) {
    char side = c[4];
    int a = (c[5] == ':') ? atoi(c + 6) : 0;
    anim = A_NONE;
    if (side == 'L' || side == 'B') setTarget(J_ARM_L, a);
    if (side == 'R' || side == 'B') setTarget(J_ARM_R, a);
  }
  else if (!strncmp_P(c, PSTR("ANIM:"), 5)) {
    const char* a = c + 5;
    if      (!strcmp_P(a, PSTR("wave")))  startAnim(A_WAVE);
    else if (!strcmp_P(a, PSTR("dance"))) startAnim(A_DANCE);
    else if (!strcmp_P(a, PSTR("cheer"))) startAnim(A_CHEER);
    else if (!strcmp_P(a, PSTR("no")))    startAnim(A_NO);
    else if (!strcmp_P(a, PSTR("yes")))   startAnim(A_YES);
    else { Serial.print(F("ERR:")); Serial.println(c); }
  }
  else if (!strncmp_P(c, PSTR("SPEED:"), 6)) moveSpeed = constrain(atoi(c + 6), 1, 5);
  else if (!strcmp_P(c, PSTR("PING")))       Serial.println(F("PONG"));
  else { Serial.print(F("ERR:")); Serial.println(c); }
}

void readSerial() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\r') continue;
    if (ch == '\n') {
      cmdBuf[cmdLen] = 0;
      if (cmdLen > 0) handleCommand(cmdBuf);
      cmdLen = 0;
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = ch;
    }
  }
}

// ---------- Касания: реакция прямо на роботе, без ноутбука ----------
void checkTouch() {
  bool h = digitalRead(PIN_TOUCH_HEAD);
  bool b = digitalRead(PIN_TOUCH_BODY);
  bool debounced = millis() - lastTouchTime > 400;

  if (h && !lastTouchHead && debounced) {
    lastTouchTime = millis();
    lastActivity = millis();
    setEmotion(F("laugh"));
    Serial.println(F("TOUCH:head"));
  }
  if (b && !lastTouchBody && debounced) {
    lastTouchTime = millis();
    lastActivity = millis();
    setEmotion(F("confused"));          // "щекотно!"
    startAnim(A_CHEER);
    Serial.println(F("TOUCH:body"));
  }
  lastTouchHead = h;
  lastTouchBody = b;
}

// ---------- Скука и сон ----------
void checkIdle() {
  unsigned long quiet = millis() - lastActivity;
  if (!isSleeping && quiet > SLEEP_AFTER) {
    setEmotion(F("sleep"));
    restPose();
  } else if (!isSleeping && !isTired && quiet > TIRED_AFTER) {
    roboEyes.setMood(TIRED);
    lcdSetFace(F_TIRED);
    isTired = true;
  }
  if (moodUntil && millis() > moodUntil) {
    moodUntil = 0;
    roboEyes.setMood(DEFAULT);
    roboEyes.setSweat(OFF);
    lcdSetFace(F_DEFAULT);
  }
}

int freeRam() {
  extern int __heap_start, *__brkval;
  int v;
  return (int)&v - (__brkval == 0 ? (int)&__heap_start : (int)__brkval);
}

// =====================================================================

void setup() {
  Serial.begin(115200);
  pinMode(LED_BUILTIN, OUTPUT);           // светодиод L на D13 выключен, чтобы не светил
  digitalWrite(LED_BUILTIN, LOW);

  pinMode(PIN_TOUCH_HEAD, INPUT_PULLUP);  // если сенсор не подключён — ложных касаний не будет
  pinMode(PIN_TOUCH_BODY, INPUT_PULLUP);
  lastTouchHead = digitalRead(PIN_TOUCH_HEAD);
  lastTouchBody = digitalRead(PIN_TOUCH_BODY);

  // без экрана робот всё равно работает: сервы, касания, команды
  Serial.println(F("BOOT"));
  Wire.begin();
  Wire.setWireTimeout(3000, true);  // если I2C-провода перепутаны — не зависаем навсегда
  Serial.print(F("I2C:"));            // какие устройства видны на шине (для проверки проводов)
  for (byte addr = 8; addr < 120; addr++) if (i2cFound(addr)) { Serial.print(' '); Serial.print(addr, HEX); }
  Serial.println(Wire.getWireTimeoutFlag() ? F(" (таймаут: проверьте SDA/SCL)") : F(""));
  Wire.clearWireTimeoutFlag();
  hasOled = i2cFound(0x3C) && display.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  if (hasOled) {
    Wire.setClock(400000);          // быстрее I2C = плавнее глаза
    roboEyes.begin(SCREEN_WIDTH, SCREEN_HEIGHT, 50);
  } else if (i2cFound(0x27) || i2cFound(0x3F)) {   // временный LCD 16x2
    lcd = new LiquidCrystal_I2C(i2cFound(0x27) ? 0x27 : 0x3F, 16, 2);
    lcd->init();
    lcd->backlight();
    randomSeed(analogRead(A0));
    Serial.println(F("LCD 16x2 найден"));
  } else {
    Serial.println(F("ERR:OLED (экран не найден, работаю без глаз)"));
  }
  eyesAwake();

  for (byte j = 0; j < NUM_JOINTS; j++) {
    servos[j].attach(joints[j].pin);
    writeJoint(j);
  }

  lastActivity = millis();
  Serial.print(F("READY free_ram="));
  Serial.println(freeRam());          // должно быть больше ~60, иначе глючит
}

void loop() {
  readSerial();
  checkTouch();
  checkIdle();
  animTick();
  moveTick();
  if (hasOled) roboEyes.update();
  lcdTick();
}
