#pragma once
// USB request: <id> <command>\n[optional binary payload].
// Response: @USB <id> <OK|ERR|JPEG|PCM> <byte count>\n<payload>\n.
// Only loop() writes USB. The capture task never retains a sensor framebuffer
// while the host reads a packet. I2S0 PDM RX and I2S1 STD TX have separate owners
// unless the wiring requires the USB audio task to alternate between them.
#include <freertos/stream_buffer.h>
#include <driver/i2s_std.h>
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
#include <driver/usb_serial_jtag.h>
#endif

bool usbAnimate = false;
SemaphoreHandle_t usbDisplayMutex;
portMUX_TYPE usbDisplayStatusLock = portMUX_INITIALIZER_UNLOCKED;
struct UsbDisplayStatus {
  int animation;
  int mood;
  bool mouthActive;
};
UsbDisplayStatus usbDisplayStatus;
int usbCallLevel = -1;
uint32_t usbCallAt;
constexpr uint32_t USB_CALL_LEASE_MS = 1800;
int usbFocusSeconds = -1;
uint32_t usbFocusAt;
constexpr uint32_t USB_FOCUS_LEASE_MS = 10000;
String usbLine;
bool usbDiscardLine = false, usbLargeRx = false;

constexpr size_t USB_PLAY_CAPACITY = 10240; // Up to 320 ms, independent of I2S DMA.
constexpr size_t USB_MIC_BLOCK = 3200;    // 100 ms of mono PCM16.
constexpr size_t USB_MIC_CAPACITY = USB_MIC_BLOCK * 5;
constexpr size_t USB_CAMERA_LIMIT = JPEG_BUFFER_SIZE;
StreamBufferHandle_t usbPlayQueue;
SemaphoreHandle_t usbAudioMutex, usbCameraMutex;
uint8_t *usbCameraLatest, *usbCameraSend;
size_t usbCameraBytes;
uint32_t usbCameraAt;
uint8_t usbMicRing[USB_MIC_CAPACITY];
size_t usbMicHead, usbMicBytes;
uint32_t usbMicAt;
bool usbMicRequested, usbAudioBusy, usbAudioFailed, usbStopRequested;
bool usbAudioSpeech;
constexpr uint32_t USB_TX_BLOCK_MS = 4;
constexpr size_t USB_TX_SAMPLES = TTS_RATE * USB_TX_BLOCK_MS / 1000;
constexpr size_t USB_TX_FADE = TTS_RATE * 3 / 1000;
constexpr uint32_t USB_TX_TAIL_MS = 3 * USB_TX_BLOCK_MS; // DMA descriptors.
int16_t usbMouthPcm[USB_TX_SAMPLES];
size_t usbMouthSamples;
uint32_t usbMouthAt;
i2s_chan_handle_t usbSpeakerTx;

void usbCaptureTask(void*) {
  for (;;) {
    camera_fb_t* fb = esp_camera_fb_get();
    if (fb) {
      if (fb->format == PIXFORMAT_JPEG && fb->len >= 4 && fb->len <= USB_CAMERA_LIMIT &&
          fb->buf[0] == 0xFF && fb->buf[1] == 0xD8 &&
          fb->buf[fb->len - 2] == 0xFF && fb->buf[fb->len - 1] == 0xD9) {
        xSemaphoreTake(usbCameraMutex, portMAX_DELAY);
        memcpy(usbCameraLatest, fb->buf, fb->len);
        usbCameraBytes = fb->len;
        usbCameraAt = millis();
        xSemaphoreGive(usbCameraMutex);
      }
      esp_camera_fb_return(fb);
    }
    delay(65);
  }
}

bool usbBeginMic() {
  i2sIn.setPinsPdmRx(I2S_MIC_CLOCK_PIN, I2S_MIC_DATA_PIN);
  return i2sIn.begin(I2S_MODE_PDM_RX, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
}

bool usbBeginSpeaker() {
  // PDM RX is only supported on I2S0 on S3. Do not let AUTO pick that port
  // for STD TX when playback happens to initialize before the microphone.
  i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
  channel.dma_desc_num = 3;
  channel.dma_frame_num = USB_TX_SAMPLES;
  channel.auto_clear = true;
  if (i2s_new_channel(&channel, &usbSpeakerTx, nullptr) != ESP_OK) return false;
  i2s_std_config_t config = {
    .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(TTS_RATE),
    .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
    .gpio_cfg = {
      .mclk = I2S_GPIO_UNUSED, .bclk = static_cast<gpio_num_t>(I2S_SPK_BCLK),
      .ws = static_cast<gpio_num_t>(I2S_SPK_LRCK), .dout = static_cast<gpio_num_t>(I2S_SPK_DIN),
      .din = I2S_GPIO_UNUSED,
    },
  };
  if (i2s_channel_init_std_mode(usbSpeakerTx, &config) == ESP_OK &&
      i2s_channel_enable(usbSpeakerTx) == ESP_OK) return true;
  i2s_del_channel(usbSpeakerTx);
  usbSpeakerTx = nullptr;
  return false;
}

void usbEndSpeaker() {
  i2s_channel_disable(usbSpeakerTx);
  i2s_del_channel(usbSpeakerTx);
  usbSpeakerTx = nullptr;
}

void usbReadMic(bool& mic, uint32_t& micReadyAt) {
  int16_t pcm[256];
  xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
  bool requested = usbMicRequested && millis() - usbMicAt < 350 && (!USB_AUDIO_SHARED_PINS || !usbAudioBusy);
  if (!requested) usbMicBytes = 0;
  xSemaphoreGive(usbAudioMutex);
  if (!requested || !usbMicReady) {
    if (mic) { i2sIn.end(); mic = false; }
    delay(4);
    return;
  }
  if (!mic) {
    mic = usbBeginMic();
    micReadyAt = millis() + 20;
    if (!mic) { delay(20); return; }
  }
  size_t bytes = 0;
  // Read full DMA blocks in the background. The serial handler never waits on I2S.
  i2s_channel_read(i2sIn.rxChan(), pcm, sizeof(pcm), &bytes, 24);
  if (!bytes || static_cast<int32_t>(millis() - micReadyAt) < 0) return;
  bytes &= ~size_t(1);
  xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
  if (!USB_AUDIO_SHARED_PINS || !usbAudioBusy) {
    size_t tail = (usbMicHead + usbMicBytes) % USB_MIC_CAPACITY;
    size_t first = min(bytes, USB_MIC_CAPACITY - tail);
    memcpy(usbMicRing + tail, pcm, first);
    memcpy(usbMicRing, reinterpret_cast<uint8_t*>(pcm) + first, bytes - first);
    size_t total = usbMicBytes + bytes;
    if (total > USB_MIC_CAPACITY) usbMicHead = (usbMicHead + total - USB_MIC_CAPACITY) % USB_MIC_CAPACITY;
    usbMicBytes = min(total, USB_MIC_CAPACITY);
  }
  xSemaphoreGive(usbAudioMutex);
}

void usbMicTask(void*) {
  bool mic = false;
  uint32_t readyAt = 0;
  for (;;) usbReadMic(mic, readyAt);
}

void usbAudioTask(void*) {
  int16_t pcm[USB_TX_SAMPLES];
  int32_t stereo[USB_TX_SAMPLES * 2];
  bool mic = false, playing = false, prefilling = false, rampIn = true;
  uint32_t queuedAt = 0, lastPcm = 0, micReadyAt = 0;
  int16_t lastSample = 0;
  for (;;) {
    xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
    bool stop = usbStopRequested;
    usbStopRequested = false;
    size_t queued = xStreamBufferBytesAvailable(usbPlayQueue);
    bool speech = usbAudioSpeech;
    size_t n = playing && !stop ? xStreamBufferReceive(usbPlayQueue, pcm, sizeof(pcm), 0) / 2 : 0;
    xSemaphoreGive(usbAudioMutex);

    bool failed = false;
    if (stop) prefilling = false;
    if (!playing && queued && !stop) {
      if (!prefilling) { prefilling = true; queuedAt = millis(); }
      if (queued < 2560 && millis() - queuedAt < 65) {
        delay(2);
        continue;
      }
      if (USB_AUDIO_SHARED_PINS && mic) { i2sIn.end(); mic = false; }
      playing = usbBeginSpeaker();
      failed = !playing;
      rampIn = true;
      lastSample = 0;
      prefilling = false;
      lastPcm = millis();
    }
    if (playing) {
      // The first iteration after enabling DMA primes with silence. At a stop
      // no more queued samples enter DMA. Ramp the last sample to zero in 3 ms.
      if (n) {
        if (rampIn) for (size_t i = 0; i < min(n, USB_TX_FADE); ++i)
          pcm[i] = static_cast<int32_t>(pcm[i]) * (i + 1) / USB_TX_FADE;
        lastPcm = millis();
      }
      int16_t tail = n ? pcm[n - 1] : lastSample;
      for (size_t i = n; i < USB_TX_SAMPLES; ++i)
        pcm[i] = i - n < USB_TX_FADE ? static_cast<int32_t>(tail) * (USB_TX_FADE - (i - n) - 1) / USB_TX_FADE : 0;
      lastSample = pcm[USB_TX_SAMPLES - 1];
      rampIn = n < USB_TX_SAMPLES;
      mono16_to_stereo32_msb(pcm, USB_TX_SAMPLES, stereo, 0.25f);
      size_t sent = 0;
      failed = i2s_channel_write(usbSpeakerTx, stereo, sizeof(stereo), &sent, 15) != ESP_OK ||
          sent != sizeof(stereo);
      if (speech && n && !failed) {
        xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
        if (!usbStopRequested) {
          memcpy(usbMouthPcm, pcm, n * sizeof(int16_t));
          usbMouthSamples = n;
          usbMouthAt = millis();
        }
        xSemaphoreGive(usbAudioMutex);
      }
      if (stop || failed || (!n && millis() - lastPcm >= USB_TX_TAIL_MS + 10)) {
        // A write returns when the ramp is queued, not when it reaches the amp.
        if (stop && !failed) delay(USB_TX_TAIL_MS);
        usbEndSpeaker();
        playing = false;
      }
    }
    if (playing) continue;
    xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
    if (failed) {
      xStreamBufferReset(usbPlayQueue);
      usbAudioFailed = true;
    }
    usbAudioBusy = xStreamBufferBytesAvailable(usbPlayQueue) != 0;
    xSemaphoreGive(usbAudioMutex);
    if (USB_AUDIO_SHARED_PINS) usbReadMic(mic, micReadyAt);
    else delay(2);
  }
}

void usbUpdateMouth() {
  static uint32_t lastSampleAt;
  const uint32_t now = millis();
  if (!mouthAssetsReady || !usbAudioMutex || now - lastSampleAt < FRAME_DELAY_MS) return;
  lastSampleAt = now;
  int16_t pcm[USB_TX_SAMPLES];
  xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
  const size_t n = millis() - usbMouthAt < 100 ? usbMouthSamples : 0;
  if (n) memcpy(pcm, usbMouthPcm, n * sizeof(int16_t));
  xSemaphoreGive(usbAudioMutex);
  if (n && !mouthTalkingMode) {
    resetMouthState();
    crossfadeActive = false;
  }
  if (!n && mouthTalkingMode) resetMouthState();
  mouthTalkingMode = n > 0;
  updateMouthFromAudioChunk(pcm, n);
}

void usbPublishDisplayStatus() {
  portENTER_CRITICAL(&usbDisplayStatusLock);
  usbDisplayStatus = {currentAnim, usbMoodAnim, usbAnimate && mouthVisible};
  portEXIT_CRITICAL(&usbDisplayStatusLock);
}

int usbCallMeterLevel(uint32_t now) {
  portENTER_CRITICAL(&usbDisplayStatusLock);
  const int level = now - usbCallAt < USB_CALL_LEASE_MS ? usbCallLevel : -1;
  portEXIT_CRITICAL(&usbDisplayStatusLock);
  return level;
}

constexpr int USB_GLASS_W = LOCAL_ANIM_ROTATE_CCW_90 ? TFT_H : TFT_W;
constexpr int USB_GLASS_H = LOCAL_ANIM_ROTATE_CCW_90 ? TFT_W : TFT_H;

uint16_t& usbDisplayPixel(uint16_t* frame, int x, int y) {
  if (LOCAL_ANIM_ROTATE_CCW_90) return frame[(TFT_H - 1 - x) * TFT_W + y];
  return frame[y * TFT_W + x];
}

int usbFocusTime(uint32_t now) {
  portENTER_CRITICAL(&usbDisplayStatusLock);
  if (now - usbFocusAt >= USB_FOCUS_LEASE_MS) usbFocusSeconds = -1;
  const int seconds = usbFocusSeconds;
  portEXIT_CRITICAL(&usbDisplayStatusLock);
  return seconds;
}

void applyUsbFocusOverlay(uint16_t* frame, int seconds, bool border) {
  constexpr int width = 116, height = 34, left = (USB_GLASS_W - width) / 2, top = 21;
  static GFXcanvas1 badge(width, height);
  static int paintedSeconds = -1;
  if (!badge.getBuffer()) return;
  if (seconds != paintedSeconds) {
    paintedSeconds = seconds;
    badge.fillScreen(0);
    badge.drawLine(13, 11, 22, 14, 1);
    badge.drawLine(22, 14, 31, 11, 1);
    badge.drawFastVLine(13, 11, 12, 1);
    badge.drawFastVLine(22, 14, 12, 1);
    badge.drawFastVLine(31, 11, 12, 1);
    badge.drawLine(13, 22, 22, 25, 1);
    badge.drawLine(22, 25, 31, 22, 1);
    char timeText[6];
    snprintf(timeText, sizeof(timeText), "%02d:%02d", seconds / 60, seconds % 60);
    badge.setTextColor(1);
    badge.setTextSize(2);
    badge.setCursor(42, 10);
    badge.print(timeText);
  }

  const uint16_t background = tft.color565(21, 59, 50);
  const uint16_t foreground = tft.color565(180, 242, 214);
  for (int y = 0; y < height; ++y) {
    const int inset = y < 3 || y >= height - 3 ? 3 : 0;
    for (int x = inset; x < width - inset; ++x) {
      usbDisplayPixel(frame, left + x, top + y) = badge.getPixel(x, y) ? foreground : background;
    }
  }
  if (!border) return;
  const uint16_t mint = tft.color565(119, 198, 168);
  for (int d = 0; d < 4; ++d) {
    for (int x = 0; x < USB_GLASS_W; ++x) {
      usbDisplayPixel(frame, x, d) = mint;
      usbDisplayPixel(frame, x, USB_GLASS_H - 1 - d) = mint;
    }
    for (int y = 4; y < USB_GLASS_H - 4; ++y) {
      usbDisplayPixel(frame, d, y) = mint;
      usbDisplayPixel(frame, USB_GLASS_W - 1 - d, y) = mint;
    }
  }
}

void applyUsbDisplayOverlays(uint16_t* frame) {
  const uint32_t now = millis();
  const int level = usbCallMeterLevel(now);
  const int focusSeconds = usbFocusTime(now);
  if (focusSeconds >= 0) applyUsbFocusOverlay(frame, focusSeconds, level < 0);
  if (level < 0) return;

  constexpr int screenW = USB_GLASS_W, screenH = USB_GLASS_H;
  constexpr int glow = 17, core = 6, perimeter = 2 * (screenW + screenH);
  static const uint16_t palette[] = {
    tft.color565(255, 92, 126), tft.color565(255, 165, 100), tft.color565(250, 223, 140),
    tft.color565(93, 224, 187), tft.color565(83, 182, 250), tft.color565(167, 117, 255),
  };
  const unsigned drift = (now / 9) % perimeter;
  const auto colorAt = [&](unsigned position) {
    unsigned step = ((position + drift) % perimeter) * 1536 / perimeter;
    unsigned segment = step >> 8;
    return blendRGB565(palette[segment], palette[(segment + 1) % 6], step & 255);
  };
  // Lay out the overlay in the same landscape coordinates as the cat artwork.
  const auto screenPixel = [&](int x, int y) -> uint16_t& {
    return usbDisplayPixel(frame, x, y);
  };
  const auto edge = [&](int x, int y, uint16_t color, int depth) {
    auto& pixel = screenPixel(x, y);
    const int alpha = depth < core ? 235 - 8 * depth : 175 * (glow - depth) / (glow - core);
    pixel = blendRGB565(pixel, color, alpha);
  };
  for (int x = 0; x < screenW; x++) {
    const auto top = colorAt(x);
    const auto bottom = colorAt(2 * screenW + screenH - 1 - x);
    for (int d = 0; d < glow; d++) {
      edge(x, d, top, d);
      edge(x, screenH - 1 - d, bottom, d);
    }
  }
  for (int y = glow; y < screenH - glow; y++) {
    const auto left = colorAt(perimeter - 1 - y);
    const auto right = colorAt(screenW + y);
    for (int d = 0; d < glow; d++) {
      edge(d, y, left, d);
      edge(screenW - 1 - d, y, right, d);
    }
  }

  constexpr int bars = 15, pitch = 8, width = bars * pitch + 12, height = 27;
  constexpr int left = (screenW - width) / 2, top = screenH - height - glow - 5;
  const uint16_t backing = tft.color565(13, 17, 31);
  for (int row = 0; row < height; row++) {
    const int inset = max(0, 5 - min(row, height - 1 - row));
    for (int x = inset; x < width - inset; x++) {
      auto& pixel = screenPixel(left + x, top + row);
      pixel = blendRGB565(pixel, backing, 212);
    }
  }
  for (int i = 0; i < bars; i++) {
    const int x = left + 7 + i * pitch;
    const float taper = 1.f - .62f * abs(i - bars / 2) / (bars / 2);
    const float motion = .69f + .31f * sinf((now % 1800) * .017f + i * 1.2f);
    const int size = 3 + level * .18f * taper * motion;
    const uint16_t tint = blendRGB565(colorAt(i * perimeter / bars), ST77XX_WHITE, 100);
    for (int row = 0; row < size; row++) {
      const int cap = row == 0 || row == size - 1;
      const int y = top + (height - size) / 2 + row;
      for (int col = cap; col < 5 - cap; col++) screenPixel(x + col, y) = tint;
    }
  }
}

void usbDisplayTask(void*) {
  for (;;) {
    xSemaphoreTake(usbDisplayMutex, portMAX_DELAY);
    if (usbAnimate) {
      usbUpdateMouth();
      refreshExpressionScreenIfNeeded();
      usbPublishDisplayStatus();
    }
    xSemaphoreGive(usbDisplayMutex);
    delay(3);
  }
}

void startUsbDisplay() {
  usbDisplayMutex = xSemaphoreCreateMutex();
  if (usbDisplayMutex &&
      xTaskCreatePinnedToCore(usbDisplayTask, "usb_face", 6144, nullptr, 1, nullptr, 0) != pdPASS) {
    vSemaphoreDelete(usbDisplayMutex);
    usbDisplayMutex = nullptr;
  }
}

void usbStopScreenAnimation() {
  if (usbDisplayMutex) xSemaphoreTake(usbDisplayMutex, portMAX_DELAY);
  usbAnimate = false;
  crossfadeActive = false;
  currentAnim = 0;
  mouthTalkingMode = false;
  resetMouthState();
  usbPublishDisplayStatus();
  if (usbDisplayMutex) xSemaphoreGive(usbDisplayMutex);
}

void startUsbMedia() {
  usbCameraMutex = xSemaphoreCreateMutex();
  if (usbCameraReady && psramFound()) {
    usbCameraLatest = static_cast<uint8_t*>(ps_malloc(USB_CAMERA_LIMIT));
    usbCameraSend = static_cast<uint8_t*>(ps_malloc(USB_CAMERA_LIMIT));
  }
  usbCameraReady = usbCameraLatest && usbCameraSend && usbCameraMutex &&
      xTaskCreatePinnedToCore(usbCaptureTask, "usb_camera", 4096, nullptr, 2, nullptr, 0) == pdPASS;

  usbAudioMutex = xSemaphoreCreateMutex();
  usbPlayQueue = xStreamBufferCreate(USB_PLAY_CAPACITY, 1);
  if (!usbAudioMutex || !usbPlayQueue) return;
  // On independent wiring, probe both channels while the other is live.
  usbMicReady = usbBeginMic();
  if (USB_AUDIO_SHARED_PINS) i2sIn.end();
  usbSpeakerReady = usbBeginSpeaker();
  if (usbSpeakerReady) usbEndSpeaker();
  if (!USB_AUDIO_SHARED_PINS) {
    i2sIn.end();
    if (usbMicReady && xTaskCreatePinnedToCore(usbMicTask, "usb_mic", 4096, nullptr, 4, nullptr, 1) != pdPASS)
      usbMicReady = false;
  }
  if (xTaskCreatePinnedToCore(usbAudioTask, "usb_audio", 4096, nullptr, 5, nullptr, 1) != pdPASS) {
    usbSpeakerReady = false;
    if (USB_AUDIO_SHARED_PINS) usbMicReady = false;
  }
}

void beginUsbTestTransport() {
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
  // The Arduino HWCDC wrapper can discard queued bytes when its connection
  // state changes. A framed binary reply needs the driver's ordered writes.
  usb_serial_jtag_driver_config_t config = {.tx_buffer_size = 4096, .rx_buffer_size = 8192};
  usbLargeRx = usb_serial_jtag_driver_install(&config) == ESP_OK;
#else
  Serial.begin(115200);
  Serial.setTimeout(1500);
#endif
}

size_t usbReadPayload(uint8_t* data, size_t size) {
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
  size_t received = 0;
  const uint32_t started = millis();
  while (received < size && millis() - started < 1500) {
    int n = usb_serial_jtag_read_bytes(data + received, size - received, pdMS_TO_TICKS(10));
    if (n > 0) received += n;
  }
  return received;
#else
  return Serial.readBytes(data, size);
#endif
}

bool usbWriteAll(const uint8_t* data, size_t size) {
  while (size) {
    const size_t block = min(size, size_t(1024));
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
    int sent = usb_serial_jtag_write_bytes(data, block, pdMS_TO_TICKS(250));
#else
    size_t sent = Serial.write(data, block);
#endif
    if (sent <= 0) return false;
    data += sent;
    size -= sent;
  }
  return true;
}

void usbReply(unsigned long id, const char* kind, const uint8_t* data, size_t size) {
  char header[64];
  int length = snprintf(header, sizeof(header), "@USB %lu %s %u\n", id, kind, static_cast<unsigned>(size));
  if (usbWriteAll(reinterpret_cast<const uint8_t*>(header), length) && usbWriteAll(data, size))
    usbWriteAll(reinterpret_cast<const uint8_t*>("\n"), 1);
}
void usbText(unsigned long id, const char* kind, const String& text) {
  usbReply(id, kind, reinterpret_cast<const uint8_t*>(text.c_str()), text.length());
}
void usbStatus(unsigned long id) {
  portENTER_CRITICAL(&usbDisplayStatusLock);
  const UsbDisplayStatus display = usbDisplayStatus;
  portEXIT_CRITICAL(&usbDisplayStatusLock);
  String s = "{\"firmware\":\"usb-test-1\",\"psram\":";
  s += psramFound() ? "true" : "false";
  s += ",\"camera\":"; s += usbCameraReady ? "true" : "false";
  s += ",\"microphone\":"; s += usbMicReady ? "true" : "false";
  s += ",\"speaker\":"; s += usbSpeakerReady ? "true" : "false";
  s += ",\"buffered_media\":true";
  s += ",\"full_duplex\":"; s += !USB_AUDIO_SHARED_PINS && usbMicReady && usbSpeakerReady ? "true" : "false";
  if (usbLargeRx) s += ",\"play_block_bytes\":3200";
  s += ",\"filesystem\":"; s += usbFsReady ? "true" : "false";
  s += ",\"emotion_display\":"; s += usbDisplayMutex ? "true" : "false";
  s += ",\"call_display\":"; s += (usbDisplayMutex && frameBuffer && maxAnimIndex) ? "true" : "false";
  s += ",\"call_mic_level\":"; s += usbCallMeterLevel(millis());
  s += ",\"focus_display\":"; s += (usbDisplayMutex && frameBuffer && maxAnimIndex) ? "true" : "false";
  s += ",\"focus_seconds\":"; s += usbFocusTime(millis());
  s += ",\"current_animation\":"; s += display.animation;
  s += ",\"emotion_animation\":"; s += display.mood;
  s += ",\"mouth_assets\":"; s += mouthAssetsReady ? "true" : "false";
  s += ",\"mouth_active\":"; s += display.mouthActive ? "true" : "false";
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

void usbQueuePcm(unsigned long id, const uint8_t* pcm, size_t bytes, bool speech) {
  xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
  bool accepted = (!usbAudioBusy || usbAudioSpeech == speech) &&
      xStreamBufferSpacesAvailable(usbPlayQueue) >= bytes;
  if (accepted) {
    if (USB_AUDIO_SHARED_PINS) usbMicBytes = 0;
    usbAudioBusy = true;
    usbAudioSpeech = speech;
    if (!speech) usbMouthSamples = 0;
    usbAudioFailed = false;
    xStreamBufferSend(usbPlayQueue, pcm, bytes, 0);
  }
  xSemaphoreGive(usbAudioMutex);
  usbText(id, "OK", accepted ? "queued" : "WAIT");
}
void usbCommand(unsigned long id, const String& cmd) {
  if (cmd == "STATUS") { usbStatus(id); return; }
  int callLevel;
  if (sscanf(cmd.c_str(), "CALLHUD %d", &callLevel) == 1) {
    if (callLevel < -1 || callLevel > 100) { usbText(id, "ERR", "invalid call meter level"); return; }
    const uint32_t now = millis();
    portENTER_CRITICAL(&usbDisplayStatusLock);
    usbCallLevel = callLevel;
    usbCallAt = now;
    portEXIT_CRITICAL(&usbDisplayStatusLock);
    usbText(id, "OK", "call display updated");
    return;
  }
  int focusSeconds;
  if (sscanf(cmd.c_str(), "FOCUSHUD %d", &focusSeconds) == 1) {
    if (focusSeconds < -1 || focusSeconds > 25 * 60) {
      usbText(id, "ERR", "invalid focus timer"); return;
    }
    const uint32_t now = millis();
    portENTER_CRITICAL(&usbDisplayStatusLock);
    usbFocusSeconds = focusSeconds;
    usbFocusAt = now;
    portEXIT_CRITICAL(&usbDisplayStatusLock);
    usbText(id, "OK", "focus display updated");
    return;
  }
  if (cmd == "STOPAUDIO") {
    if (!usbSpeakerReady) { usbText(id, "ERR", "speaker unavailable"); return; }
    xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
    xStreamBufferReset(usbPlayQueue);
    usbMouthSamples = 0;
    usbStopRequested = true;
    usbAudioFailed = false;
    xSemaphoreGive(usbAudioMutex);
    usbText(id, "OK", "stopped"); return;
  }
  if (cmd == "STOP") {
    usbStopScreenAnimation();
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
    xSemaphoreTake(usbCameraMutex, portMAX_DELAY);
    size_t bytes = millis() - usbCameraAt < 1000 ? usbCameraBytes : 0;
    if (bytes) memcpy(usbCameraSend, usbCameraLatest, bytes);
    xSemaphoreGive(usbCameraMutex);
    if (!bytes) { usbText(id, "ERR", "camera capture failed"); return; }
    usbReply(id, "JPEG", usbCameraSend, bytes); return;
  }
  if (cmd == "MIC" || cmd == "MIC POLL") {
    if (!usbMicReady) { usbText(id, "ERR", "microphone init failed"); return; }
    static uint8_t pcm[USB_MIC_BLOCK];
    bool poll = cmd == "MIC POLL";
    uint32_t started = millis();
    do {
      xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
      if (!usbMicRequested || millis() - usbMicAt >= 350) usbMicBytes = 0;
      usbMicRequested = true;
      usbMicAt = millis();
      bool busy = USB_AUDIO_SHARED_PINS && usbAudioBusy;
      bool ready = !busy && usbMicBytes >= sizeof(pcm);
      if (ready) {
        size_t first = min(sizeof(pcm), USB_MIC_CAPACITY - usbMicHead);
        memcpy(pcm, usbMicRing + usbMicHead, first);
        memcpy(pcm + first, usbMicRing, sizeof(pcm) - first);
        usbMicHead = (usbMicHead + sizeof(pcm)) % USB_MIC_CAPACITY;
        usbMicBytes -= sizeof(pcm);
      }
      xSemaphoreGive(usbAudioMutex);
      if (ready) { usbReply(id, "PCM", pcm, sizeof(pcm)); return; }
      if (poll) { usbText(id, "OK", "WAIT"); return; }
      if (busy) break;
      delay(6); // Compatibility for unnegotiated clients that expect PCM directly.
    } while (millis() - started < 250);
    usbText(id, "ERR", "microphone paused or no samples");
    return;
  }
  if (cmd == "DRAIN") {
    if (!usbSpeakerReady) { usbText(id, "ERR", "speaker unavailable"); return; }
    xSemaphoreTake(usbAudioMutex, portMAX_DELAY);
    bool busy = usbAudioBusy, failed = usbAudioFailed;
    xSemaphoreGive(usbAudioMutex);
    usbText(id, failed ? "ERR" : "OK", failed ? "speaker DMA failed" : busy ? "WAIT" : "drained");
    return;
  }
  if (sscanf(cmd.c_str(), "TONE %d %d", &freq, &volume) == 2) {
    if (!usbSpeakerReady || freq < 100 || freq > 2000 || volume < 1 || volume > 50) {
      usbText(id, "ERR", "invalid tone or speaker unavailable"); return;
    }
    static int16_t pcm[TTS_RATE * 300 / 1000];
    for (size_t i = 0; i < sizeof(pcm) / sizeof(*pcm); ++i) {
      float envelope = min(1.0f, min(float(i), float(sizeof(pcm) / sizeof(*pcm) - i - 1)) / 64.0f);
      pcm[i] = 32767.0f * 0.014f * volume * envelope * sinf(2.0f * PI * freq * i / TTS_RATE);
    }
    usbQueuePcm(id, reinterpret_cast<const uint8_t*>(pcm), sizeof(pcm), false); return;
  }
  if (sscanf(cmd.c_str(), "PLAY %d", &value) == 1) {
    // Fixed-size short chunks keep stop/connection handling responsive.
    if (value <= 0 || value > 3200 || value % 2) { usbText(id, "ERR", "invalid PCM size"); return; }
    static uint8_t pcm[3200];
    size_t n = usbReadPayload(pcm, value);
    if (n != static_cast<size_t>(value) || !usbSpeakerReady) { usbText(id, "ERR", "PCM incomplete or speaker unavailable"); return; }
    usbQueuePcm(id, pcm, n, cmd.endsWith(" VOICE")); return;
  }
  if (sscanf(cmd.c_str(), "COLOR %d", &value) == 1 && value >= 0 && value <= 4) {
    usbStopScreenAnimation();
    const uint16_t colors[] = {ST77XX_RED, ST77XX_GREEN, ST77XX_BLUE, ST77XX_WHITE, ST77XX_BLACK};
    setTftRotationIfNeeded(0); tft.fillScreen(colors[value]);
    usbText(id, "OK", "screen color set; inspect display"); return;
  }
  if (cmd == "SCREEN" || cmd == "SCREEN STREAM") {
    if (!frameBuffer) { usbText(id, "ERR", "screen buffer unavailable; enable PSRAM"); return; }
    usbStopScreenAnimation();
    // READY handshake prevents binary bytes being interpreted as commands on failure.
    usbText(id, "OK", "READY");
    size_t size = TFT_W * TFT_H * 2;
    for (size_t offset = 0; offset < size;) {
      size_t block = cmd == "SCREEN STREAM" ? min(size - offset, size_t(3200)) : size;
      if (usbReadPayload(reinterpret_cast<uint8_t*>(frameBuffer) + offset, block) != block) {
        usbText(id, "ERR", "screen transfer incomplete"); return;
      }
      offset += block;
      if (offset < size) usbText(id, "OK", "NEXT");
    }
    setTftRotationIfNeeded(0);
    tft.drawRGBBitmap(0, 0, frameBuffer, TFT_W, TFT_H);
    usbText(id, "OK", "screen image displayed"); return;
  }
  if (sscanf(cmd.c_str(), "ANIM %d", &value) == 1) {
    if (!isAnimAvailable(value)) { usbText(id, "ERR", "animation asset missing"); return; }
    if (!usbDisplayMutex) { usbText(id, "ERR", "display task unavailable"); return; }
    xSemaphoreTake(usbDisplayMutex, portMAX_DELAY);
    screenPageMode = SCREEN_PAGE_EXPRESSION; usbAnimate = true;
    startExpressionAnimation(value);
    usbPublishDisplayStatus();
    xSemaphoreGive(usbDisplayMutex);
    usbText(id, "OK", "animation started"); return;
  }
  if (sscanf(cmd.c_str(), "FACE %d", &value) == 1) {
    if (value < 1 || value > MAX_ANIMS) { usbText(id, "ERR", "invalid expression"); return; }
    if (!usbDisplayMutex) { usbText(id, "ERR", "display task unavailable"); return; }
    xSemaphoreTake(usbDisplayMutex, portMAX_DELAY);
    int mood = value <= 3 ? 0 : value;
    if (!isAnimAvailable(mood)) mood = 0;
    if (!usbAnimate || usbMoodAnim != mood || (mood && currentAnim != mood)) {
      usbMoodAnim = mood;
      screenPageMode = SCREEN_PAGE_EXPRESSION;
      usbAnimate = mood || pickIdleLikeAnim();
      if (mood) startExpressionAnimation(mood);
      else if (usbAnimate) startIdleAnimationLoop();
    }
    usbPublishDisplayStatus();
    xSemaphoreGive(usbDisplayMutex);
    usbText(id, "OK", "expression updated"); return;
  }
  usbText(id, "ERR", "unsupported USB command");
}
void serviceUsbTest() {
  for (;;) {
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
    char c;
    if (usb_serial_jtag_read_bytes(&c, 1, 0) != 1) break;
#else
    int c = Serial.read();
    if (c < 0) break;
#endif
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
