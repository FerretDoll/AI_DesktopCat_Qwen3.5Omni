#pragma once
// USB request: <id> <command>\n[optional binary payload].
// Response: @USB <id> <OK|ERR|JPEG|PCM> <byte count>\n<payload>\n.
// Only loop() owns serial and hardware in USB mode; no network/capture tasks run.
bool usbAnimate = false;
String usbLine;
bool usbDiscardLine = false;

void usbReply(unsigned long id, const char* kind, const uint8_t* data, size_t size) {
  Serial.printf("@USB %lu %s %u\n", id, kind, static_cast<unsigned>(size));
  Serial.write(data, size);
  Serial.write('\n');
}
void usbText(unsigned long id, const char* kind, const String& text) {
  usbReply(id, kind, reinterpret_cast<const uint8_t*>(text.c_str()), text.length());
}
void usbStatus(unsigned long id) {
  String s = "{\"firmware\":\"usb-test-1\",\"psram\":";
  s += psramFound() ? "true" : "false";
  s += ",\"camera\":"; s += usbCameraReady ? "true" : "false";
  s += ",\"microphone\":"; s += usbMicReady ? "true" : "false";
  s += ",\"speaker\":"; s += usbSpeakerReady ? "true" : "false";
  s += ",\"filesystem\":"; s += usbFsReady ? "true" : "false";
  s += ",\"animations\":[";
  bool first = true;
  for (int i = 1; i <= maxAnimIndex; i++) if (isAnimAvailable(i)) {
    if (!first) s += ',';
    s += i; first = false;
  }
  s += "],\"angles\":[";
  for (int i = 0; i < SERVO_COUNT; i++) { if (i) s += ','; s += currentServoAngles[i]; }
  s += "]}";
  usbText(id, "OK", s);
}
void usbCommand(unsigned long id, const String& cmd) {
  if (cmd == "STATUS") { usbStatus(id); return; }
  if (cmd == "STOP") {
    usbAnimate = false; currentAnim = 0; crossfadeActive = false;
    // Hold current servo targets: no unexpected recenter movement.
    usbText(id, "OK", "stopped"); return;
  }
  if (cmd == "CENTER") {
    for (int i = 0; i < SERVO_COUNT; i++) writeServoLogical(i, 90);
    usbStatus(id); return;
  }
  int ch, value, freq, volume;
  if (sscanf(cmd.c_str(), "SERVO %d %d", &ch, &value) == 2) {
    if (ch < 0 || ch >= SERVO_COUNT || value < (ch == HEAD_PITCH_INDEX ? 70 : 50) || value > (ch == HEAD_PITCH_INDEX ? 96 : 130)) {
      usbText(id, "ERR", "servo outside test limits"); return;
    }
    writeServoLogical(ch, value); usbStatus(id); return;
  }
  if (cmd == "CAMERA") {
    if (!usbCameraReady) { usbText(id, "ERR", "camera init failed"); return; }
    camera_fb_t* fb = esp_camera_fb_get();
    if (!fb) { usbText(id, "ERR", "camera capture failed"); return; }
    usbReply(id, "JPEG", fb->buf, fb->len); esp_camera_fb_return(fb); return;
  }
  if (cmd == "MIC") {
    if (!usbMicReady) { usbText(id, "ERR", "microphone init failed"); return; }
    int16_t pcm[1600]; size_t n = 0; uint32_t started = millis();
    while (n < 1600 && millis() - started < 250) {
      int sample = i2sIn.read();
      if (sample != -1) pcm[n++] = static_cast<int16_t>(sample);
      else delay(1);
    }
    if (!n) { usbText(id, "ERR", "microphone has no samples"); return; }
    usbReply(id, "PCM", reinterpret_cast<uint8_t*>(pcm), n * 2); return;
  }
  if (sscanf(cmd.c_str(), "TONE %d %d", &freq, &volume) == 2) {
    if (!usbSpeakerReady || freq < 100 || freq > 2000 || volume < 1 || volume > 50) {
      usbText(id, "ERR", "invalid tone or speaker unavailable"); return;
    }
    startTone(freq, 300, volume); usbText(id, "OK", "tone finished"); return;
  }
  if (sscanf(cmd.c_str(), "PLAY %d", &value) == 1) {
    // Fixed-size short chunks keep stop/connection handling responsive.
    if (value <= 0 || value > 3200 || value % 2) { usbText(id, "ERR", "invalid PCM size"); return; }
    static uint8_t pcm[3200];
    size_t n = Serial.readBytes(pcm, value);
    if (n != static_cast<size_t>(value) || !usbSpeakerReady) { usbText(id, "ERR", "PCM incomplete or speaker unavailable"); return; }
    static int32_t stereo[3200];
    mono16_to_stereo32_msb(reinterpret_cast<int16_t*>(pcm), n / 2, stereo, 0.25f);
    i2sOut.write(reinterpret_cast<uint8_t*>(stereo), n * 4);
    usbText(id, "OK", "played"); return;
  }
  if (sscanf(cmd.c_str(), "COLOR %d", &value) == 1 && value >= 0 && value <= 4) {
    usbAnimate = false; crossfadeActive = false; currentAnim = 0;
    const uint16_t colors[] = {ST77XX_RED, ST77XX_GREEN, ST77XX_BLUE, ST77XX_WHITE, ST77XX_BLACK};
    setTftRotationIfNeeded(0); tft.fillScreen(colors[value]);
    usbText(id, "OK", "screen color set; inspect display"); return;
  }
  if (cmd == "SCREEN") {
    if (!frameBuffer) { usbText(id, "ERR", "screen buffer unavailable; enable PSRAM"); return; }
    // READY handshake prevents binary bytes being interpreted as commands on failure.
    usbText(id, "OK", "READY");
    size_t size = TFT_W * TFT_H * 2;
    if (Serial.readBytes(reinterpret_cast<uint8_t*>(frameBuffer), size) != size) {
      usbText(id, "ERR", "screen transfer incomplete"); return;
    }
    usbAnimate = false; setTftRotationIfNeeded(0);
    tft.drawRGBBitmap(0, 0, frameBuffer, TFT_W, TFT_H);
    usbText(id, "OK", "screen image displayed"); return;
  }
  if (sscanf(cmd.c_str(), "ANIM %d", &value) == 1) {
    if (!isAnimAvailable(value)) { usbText(id, "ERR", "animation asset missing"); return; }
    screenPageMode = SCREEN_PAGE_EXPRESSION; usbAnimate = true;
    startExpressionAnimation(value); usbText(id, "OK", "animation started"); return;
  }
  usbText(id, "ERR", "unsupported USB command");
}
void serviceUsbTest() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      if (!usbDiscardLine) {
        int split = usbLine.indexOf(' ');
        if (split > 0) usbCommand(strtoul(usbLine.c_str(), nullptr, 10), usbLine.substring(split + 1));
      }
      usbLine = ""; usbDiscardLine = false;
    } else if (c != '\r' && !usbDiscardLine) {
      if (usbLine.length() < 160) usbLine += c;
      else { usbLine = ""; usbDiscardLine = true; }
    }
  }
}
