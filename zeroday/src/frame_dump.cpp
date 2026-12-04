// v1.00 — Opt-in PNG frame dump for unattended test runs, no macOS Screen Recording permission needed.
//         ZERODAY_FRAME_DUMP=<dir> turns it on: every ZERODAY_FRAME_DUMP_SECS seconds (default 10) the front buffer a
//         VdSwap presented is copied out of guest memory on the next VdSwap, then untiled and written as
//         <dir>/frame-<seconds since start>.png on a detached thread, at most ZERODAY_FRAME_DUMP_MAX frames (default 40).
//         Guest memory only holds the front buffer when gpu.xenos.readback_resolve is not none; main.cpp sets fast.
#include <dlfcn.h>

#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <format>
#include <mutex>
#include <optional>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

#include <SDL3/SDL_surface.h>

#include <rex/logging/log_category.h>
#include <rex/memory/mapped_ptr.h>
#include <rex/ppc/hook.h>
#include <rex/xenos/fetch.h>
#include <rex/xenos/texture.h>

namespace {

using rex::u32;
using rex::u8;
using Clock = std::chrono::steady_clock;

const Clock::time_point kStart = Clock::now();

struct Config {
  std::filesystem::path dir;  // empty when the dump is off
  Clock::duration period;
  u32 max_frames;
};

u32 EnvCount(const char* name, u32 fallback) {
  const char* text = std::getenv(name);
  if (!text || !*text) {
    return fallback;
  }
  char* end = nullptr;
  const unsigned long value = std::strtoul(text, &end, 10);
  return (*end == '\0' && value > 0) ? static_cast<u32>(value) : fallback;
}

const Config& GetConfig() {
  static const Config config = [] {
    const char* dir = std::getenv("ZERODAY_FRAME_DUMP");
    return Config{dir ? dir : "", std::chrono::seconds(EnvCount("ZERODAY_FRAME_DUMP_SECS", 10)),
                  EnvCount("ZERODAY_FRAME_DUMP_MAX", 40)};
  }();
  return config;
}

struct Frame {
  rex::xenos::TextureFetch fetch;  // host order
  u32 seconds;
};

/** Returns component value 0..255 of an 8_8_8_8 or 2_10_10_10 texel, X in the low bits. */
u8 Component(u32 texel, bool is_10bit, u32 index) {
  if (!is_10bit) {
    return static_cast<u8>(texel >> (8 * index));
  }
  if (index == 3) {
    return static_cast<u8>((texel >> 30) * 85);
  }
  return static_cast<u8>((texel >> (10 * index + 2)) & 0xFF);
}

/** Untiles 32 bpp texels already in host order, applies the fetch swizzle and writes an opaque PNG. */
void WritePng(const Frame& frame, const std::vector<u8>& texels, std::filesystem::path path) {
  const rex::xenos::TextureFetch& fetch = frame.fetch;
  const u32 width = fetch.size_2d.width + 1;
  const u32 height = fetch.size_2d.height + 1;
  const u32 pitch = fetch.pitch << 5;
  const bool is_10bit = fetch.format == rex::xenos::TextureFormat::k_2_10_10_10_AS_16_16_16_16;

  std::vector<u8> rgba(size_t{width} * height * 4);
  u8* out = rgba.data();
  for (u32 y = 0; y < height; ++y) {
    for (u32 x = 0; x < width; ++x, out += 4) {
      const size_t offset = fetch.tiled ? static_cast<size_t>(rex::xenos::GetTiledOffset2D(
                                              static_cast<rex::i32>(x), static_cast<rex::i32>(y), pitch, 2))
                                        : (size_t{y} * pitch + x) * 4;
      u32 texel;
      std::memcpy(&texel, texels.data() + offset, sizeof(texel));
      for (u32 c = 0; c < 3; ++c) {
        const u32 select = (fetch.swizzle >> (3 * c)) & 7;
        out[c] = select < 4 ? Component(texel, is_10bit, select) : (select == 5 ? 255 : 0);
      }
      out[3] = 255;
    }
  }

  std::filesystem::path partial = path;
  partial += ".partial";
  SDL_Surface* surface =
      SDL_CreateSurfaceFrom(static_cast<int>(width), static_cast<int>(height), SDL_PIXELFORMAT_RGBA32,
                            rgba.data(), static_cast<int>(width * 4));
  const bool saved = surface && SDL_SavePNG(surface, partial.c_str());
  SDL_DestroySurface(surface);
  if (!saved) {
    REXLOG_WARN("frame dump: writing {} failed: {}", partial.string(), SDL_GetError());
    return;
  }
  std::error_code error;
  std::filesystem::rename(partial, path, error);
  if (error) {
    REXLOG_WARN("frame dump: renaming {} failed: {}", partial.string(), error.message());
    return;
  }
  REXLOG_INFO("frame dump: {} ({}x{})", path.string(), width, height);
}

/** Copies the presented front buffer out of guest memory and hands the encode to a thread. */
void Capture(u8* base, const Frame& frame) {
  const rex::xenos::TextureFetch& fetch = frame.fetch;
  if (fetch.format != rex::xenos::TextureFormat::k_8_8_8_8 &&
      fetch.format != rex::xenos::TextureFormat::k_2_10_10_10_AS_16_16_16_16) {
    REXLOG_WARN("frame dump: front buffer format {} not handled", static_cast<u32>(fetch.format));
    return;
  }
  const u32 width = fetch.size_2d.width + 1;
  const u32 height = fetch.size_2d.height + 1;
  const u32 pitch = fetch.pitch << 5;
  const size_t size = fetch.tiled ? rex::xenos::GetTiledAddressUpperBound2D(width, height, pitch, 2)
                                  : size_t{pitch} * height * 4;
  std::vector<u8> texels(size);
  rex::xenos::CopySwapBlock(fetch.endianness, texels.data(),
                            rex::memory::GuestPtr<const u8*>(base, fetch.base_address << 12), size);

  const Config& config = GetConfig();
  std::thread([frame, texels = std::move(texels),
               path = config.dir / std::format("frame-{:05}.png", frame.seconds)] {
    WritePng(frame, texels, path);
  }).detach();
}

void DumpOnSwap(u8* base, u32 fetch_address) {
  const Config& config = GetConfig();
  if (config.dir.empty()) {
    return;
  }
  static std::mutex mutex;
  static std::optional<Frame> pending;
  static u32 scheduled = 0;
  static Clock::time_point next_due = kStart + config.period;
  const std::lock_guard lock(mutex);

  // One swap later the GPU should be resolving into the other front buffer, so this one is not being written.
  if (pending) {
    Capture(base, *pending);
    pending.reset();
  }
  const auto now = Clock::now();
  if (scheduled >= config.max_frames || now < next_due) {
    return;
  }
  if (scheduled == 0) {
    std::error_code error;
    std::filesystem::create_directories(config.dir, error);
  }
  Frame frame{};
  rex::xenos::CopySwapBlock(rex::xenos::Endian::k8in32, &frame.fetch,
                            rex::memory::GuestPtr<const u8*>(base, fetch_address), sizeof(frame.fetch));
  frame.seconds = static_cast<u32>(std::chrono::duration_cast<std::chrono::seconds>(now - kStart).count());
  pending = frame;
  next_due = now + config.period;
  ++scheduled;
}

using GuestFunction = void (*)(PPCContext&, u8*);

}  // namespace

// Replaces the SDK's VdSwap export (docs: hooks.md, Export Macros) and runs the SDK one, found past this image
// through the dynamic linker, so every present is observable without a codegen change. r4 is the front buffer fetch.
REX_HOOK_RAW(__imp__VdSwap) {
  static const auto sdk_vd_swap = reinterpret_cast<GuestFunction>(dlsym(RTLD_NEXT, "__imp__VdSwap"));
  if (!sdk_vd_swap) {
    REXLOG_ERROR("frame dump: the SDK VdSwap export was not found");
    std::abort();
  }
  const u32 fetch_address = ctx.r4.u32;
  sdk_vd_swap(ctx, base);
  DumpOnSwap(base, fetch_address);
}
