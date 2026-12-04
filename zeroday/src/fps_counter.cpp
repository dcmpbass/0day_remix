// v1.00 — Count guest presents immediately after VdSwap returns.
#include <chrono>
#include <cstdint>
#include <mutex>

#include <rex/logging/log_category.h>

void ZerodayCountPresent() {
  using Clock = std::chrono::steady_clock;
  static std::mutex mutex;
  const std::lock_guard lock(mutex);
  const auto now = Clock::now();
  static auto window_start = now;
  static std::uint64_t frames = 0;

  ++frames;
  const auto elapsed = now - window_start;
  if (elapsed >= std::chrono::seconds(5)) {
    REXLOG_INFO("fps: {:.1f}", frames / std::chrono::duration<double>(elapsed).count());
    frames = 0;
    window_start = now;
  }
}
