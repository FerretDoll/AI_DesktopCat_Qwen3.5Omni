#include <Arduino.h>
#include <ESP_I2S.h>
#include <esp_camera.h>

// Board self-test for ESP32-S3 Sense / Seeed Studio XIAO ESP32S3 Sense.
// Tests only the main board, camera, PSRAM, and onboard PDM microphone.
// All logs go through USB serial. No display, servos, speaker, WiFi,
// network stack, or filesystem are used.

namespace {

constexpr int SERIAL_BAUD = 115200;
constexpr uint32_t CAMERA_TEST_INTERVAL_MS = 5000;
constexpr uint32_t MIC_REPORT_INTERVAL_MS = 1000;
constexpr int SAMPLE_RATE = 16000;
constexpr int MIC_CLOCK_PIN = 42;
constexpr int MIC_DATA_PIN = 41;

constexpr int CAM_PIN_PWDN = -1;
constexpr int CAM_PIN_RESET = -1;
constexpr int CAM_PIN_XCLK = 10;
constexpr int CAM_PIN_SIOD = 40;
constexpr int CAM_PIN_SIOC = 39;
constexpr int CAM_PIN_D7 = 48;
constexpr int CAM_PIN_D6 = 11;
constexpr int CAM_PIN_D5 = 12;
constexpr int CAM_PIN_D4 = 14;
constexpr int CAM_PIN_D3 = 16;
constexpr int CAM_PIN_D2 = 18;
constexpr int CAM_PIN_D1 = 17;
constexpr int CAM_PIN_D0 = 15;
constexpr int CAM_PIN_VSYNC = 38;
constexpr int CAM_PIN_HREF = 47;
constexpr int CAM_PIN_PCLK = 13;

I2SClass i2sMic;
bool cameraReady = false;
bool micReady = false;
uint32_t lastCameraTestMs = 0;
uint32_t lastMicReportMs = 0;

uint32_t micSampleCount = 0;
uint64_t micSquareSum = 0;
int64_t micSum = 0;
int32_t micMin = 32767;
int32_t micMax = -32768;

const char* pixformatName(pixformat_t fmt) {
  switch (fmt) {
    case PIXFORMAT_RGB565: return "RGB565";
    case PIXFORMAT_YUV422: return "YUV422";
    case PIXFORMAT_GRAYSCALE: return "GRAYSCALE";
    case PIXFORMAT_JPEG: return "JPEG";
    case PIXFORMAT_RGB888: return "RGB888";
    case PIXFORMAT_RAW: return "RAW";
    case PIXFORMAT_RGB444: return "RGB444";
    case PIXFORMAT_RGB555: return "RGB555";
    default: return "UNKNOWN";
  }
}

void printResetReason() {
  Serial.printf("[BOOT] Chip model: %s, rev %d, cores %d\n",
                ESP.getChipModel(), ESP.getChipRevision(), ESP.getChipCores());
  Serial.printf("[BOOT] CPU: %u MHz, flash: %u bytes\n",
                ESP.getCpuFreqMHz(), ESP.getFlashChipSize());
  Serial.printf("[BOOT] Heap: %u free / %u min free\n",
                ESP.getFreeHeap(), ESP.getMinFreeHeap());
  Serial.printf("[BOOT] PSRAM: %s, size: %u bytes, free: %u bytes\n",
                psramFound() ? "FOUND" : "NOT FOUND",
                ESP.getPsramSize(),
                ESP.getFreePsram());
}

bool initCamera() {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = CAM_PIN_D0;
  config.pin_d1 = CAM_PIN_D1;
  config.pin_d2 = CAM_PIN_D2;
  config.pin_d3 = CAM_PIN_D3;
  config.pin_d4 = CAM_PIN_D4;
  config.pin_d5 = CAM_PIN_D5;
  config.pin_d6 = CAM_PIN_D6;
  config.pin_d7 = CAM_PIN_D7;
  config.pin_xclk = CAM_PIN_XCLK;
  config.pin_pclk = CAM_PIN_PCLK;
  config.pin_vsync = CAM_PIN_VSYNC;
  config.pin_href = CAM_PIN_HREF;
  config.pin_sscb_sda = CAM_PIN_SIOD;
  config.pin_sscb_scl = CAM_PIN_SIOC;
  config.pin_pwdn = CAM_PIN_PWDN;
  config.pin_reset = CAM_PIN_RESET;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size = psramFound() ? FRAMESIZE_VGA : FRAMESIZE_QVGA;
  config.jpeg_quality = 14;
  config.fb_count = psramFound() ? 2 : 1;
  config.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  config.grab_mode = CAMERA_GRAB_LATEST;

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[CAM] init FAILED: 0x%08X\n", static_cast<unsigned int>(err));
    return false;
  }

  sensor_t* sensor = esp_camera_sensor_get();
  if (sensor) {
    sensor->set_vflip(sensor, 1);
    sensor->set_brightness(sensor, 0);
    sensor->set_saturation(sensor, 0);
  }

  Serial.printf("[CAM] init OK, frame=%s, fb_count=%d\n",
                psramFound() ? "VGA" : "QVGA",
                config.fb_count);
  return true;
}

bool initMic() {
  i2sMic.setPinsPdmRx(MIC_CLOCK_PIN, MIC_DATA_PIN);
  if (!i2sMic.begin(I2S_MODE_PDM_RX, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_16BIT,
                    I2S_SLOT_MODE_MONO)) {
    Serial.println("[MIC] init FAILED");
    return false;
  }

  Serial.printf("[MIC] init OK, PDM clk=GPIO%d data=GPIO%d rate=%d Hz\n",
                MIC_CLOCK_PIN, MIC_DATA_PIN, SAMPLE_RATE);
  return true;
}

void runCameraTest() {
  if (!cameraReady) return;

  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("[CAM] capture FAILED");
    return;
  }

  Serial.printf("[CAM] capture OK: %ux%u, %u bytes, format=%s, timestamp=%u.%06u\n",
                fb->width, fb->height, fb->len, pixformatName(fb->format),
                static_cast<unsigned int>(fb->timestamp.tv_sec),
                static_cast<unsigned int>(fb->timestamp.tv_usec));

  if (fb->len < 2000) {
    Serial.println("[CAM] warning: JPEG is very small; check lens cover/cable/module.");
  }

  esp_camera_fb_return(fb);
}

void readMicSamplesFor(uint32_t budgetMs) {
  if (!micReady) return;

  const uint32_t start = millis();
  while (millis() - start < budgetMs) {
    int sample = i2sMic.read();
    if (sample == -1) {
      delay(1);
      continue;
    }

    int32_t value = static_cast<int16_t>(sample & 0xFFFF);
    micSampleCount++;
    int64_t squareValue = value;
    micSquareSum += static_cast<uint64_t>(squareValue * squareValue);
    micSum += value;
    micMin = min(micMin, value);
    micMax = max(micMax, value);

    if (micSampleCount >= 16000) {
      break;
    }
  }
}

void reportMic() {
  if (!micReady) return;

  if (micSampleCount == 0) {
    Serial.println("[MIC] no samples read");
    return;
  }

  double mean = static_cast<double>(micSum) / micSampleCount;
  double rawMeanSquare = static_cast<double>(micSquareSum) / micSampleCount;
  double variance = rawMeanSquare - mean * mean;
  if (variance < 0) variance = 0;
  double acRms = sqrt(variance);
  int32_t peakToPeak = micMax - micMin;
  Serial.printf("[MIC] samples=%u, min=%ld, max=%ld, p2p=%ld, ac_rms=%.1f, dc=%.1f",
                micSampleCount,
                static_cast<long>(micMin),
                static_cast<long>(micMax),
                static_cast<long>(peakToPeak),
                acRms,
                mean);

  if (peakToPeak < 250 && acRms < 25.0) {
    Serial.print("  status=quiet/no input");
  } else if (peakToPeak > 60000) {
    Serial.print("  status=clipping/too loud");
  } else {
    Serial.print("  status=active");
  }
  Serial.println();

  micSampleCount = 0;
  micSquareSum = 0;
  micSum = 0;
  micMin = 32767;
  micMax = -32768;
}

void printHelp() {
  Serial.println();
  Serial.println("=== ESP32-S3 Sense USB-only board self-test ===");
  Serial.println("Open Serial Monitor at 115200 baud over USB.");
  Serial.println("Expected:");
  Serial.println("  [BOOT] PSRAM: FOUND");
  Serial.println("  [CAM] init OK and capture OK every 5 seconds");
  Serial.println("  [MIC] peak/rms changes when you speak or tap near the microphone");
  Serial.println("ESP32 does not connect to WiFi; the computer handles any network access.");
  Serial.println("No screen, servo, speaker, WiFi, or server is required.");
  Serial.println("==========================================");
  Serial.println();
}

}  // namespace

void setup() {
  Serial.begin(SERIAL_BAUD);
  delay(2500);

  printHelp();
  printResetReason();

  cameraReady = initCamera();
  micReady = initMic();

  Serial.println("[TEST] setup complete");
}

void loop() {
  readMicSamplesFor(10);

  uint32_t now = millis();
  if (now - lastMicReportMs >= MIC_REPORT_INTERVAL_MS) {
    lastMicReportMs = now;
    reportMic();
  }

  if (now - lastCameraTestMs >= CAMERA_TEST_INTERVAL_MS) {
    lastCameraTestMs = now;
    runCameraTest();
  }

  delay(1);
}






