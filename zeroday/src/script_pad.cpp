// v1.00 — Scripted virtual pad for 0 Day Attack on Earth.
#include "script_pad.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <sstream>

#include <rex/hid/input_driver.h>
#include <rex/logging/log_category.h>

namespace zeroday {
namespace {

using namespace rex::hid;
using Clock = std::chrono::steady_clock;

constexpr PadDeviceID kPadId{1};

struct Token {
  std::string_view name;
  PadState state;
};

constexpr Token kTokens[] = {
    {"A", {.buttons = kPadA}},
    {"B", {.buttons = kPadB}},
    {"X", {.buttons = kPadX}},
    {"Y", {.buttons = kPadY}},
    {"START", {.buttons = kPadStart}},
    {"BACK", {.buttons = kPadBack}},
    {"LB", {.buttons = kPadLeftShoulder}},
    {"RB", {.buttons = kPadRightShoulder}},
    {"LT", {.left_trigger = 255}},
    {"RT", {.right_trigger = 255}},
    {"DUP", {.buttons = kPadDPadUp}},
    {"DDOWN", {.buttons = kPadDPadDown}},
    {"DLEFT", {.buttons = kPadDPadLeft}},
    {"DRIGHT", {.buttons = kPadDPadRight}},
    {"LS_UP", {.thumb_ly = 32767}},
    {"LS_DOWN", {.thumb_ly = -32768}},
    {"LS_LEFT", {.thumb_lx = -32768}},
    {"LS_RIGHT", {.thumb_lx = 32767}},
};

void Merge(PadState& state, const PadState& added) {
  state.buttons |= added.buttons;
  state.left_trigger |= added.left_trigger;
  state.right_trigger |= added.right_trigger;
  if (added.thumb_lx) {
    state.thumb_lx = added.thumb_lx;
  }
  if (added.thumb_ly) {
    state.thumb_ly = added.thumb_ly;
  }
}

struct Event {
  double start_s = 0;
  double end_s = 0;
  std::string combo;
  PadState state;
  bool logged = false;
};

bool ParseEvent(std::istream& fields, Event& event) {
  double hold_ms;
  if (!(fields >> event.start_s >> hold_ms >> event.combo) ||
      event.start_s < 0 || hold_ms <= 0) {
    return false;
  }
  event.end_s = event.start_s + hold_ms / 1000.0;
  if (!std::isfinite(event.end_s) || event.end_s <= event.start_s ||
      (fields >> std::ws).peek() != std::char_traits<char>::eof()) {
    return false;
  }

  std::string_view remaining = event.combo;
  for (;;) {
    const auto separator = remaining.find('+');
    const auto token = std::ranges::find(kTokens, remaining.substr(0, separator), &Token::name);
    if (token == std::end(kTokens)) {
      return false;
    }
    Merge(event.state, token->state);
    if (separator == std::string_view::npos) {
      return true;
    }
    remaining.remove_prefix(separator + 1);
  }
}

class ScriptPadDriver final : public IInputDriver {
 public:
  std::string_view GetName() const override { return kScriptPadDriverName; }

  rex::Result<void> Initialize(rex::IDriverContext&) override {
    if (const char* path = std::getenv("ZERODAY_PAD_SCRIPT"); path && *path) {
      LoadScript(path);
    }
    start_ = Clock::now();
    return {};
  }

  void Shutdown() override {}

  rex::u64 GetDeviceRevision() const override { return 1; }

  void EnumerateDevices(std::vector<PadDevice>& out) override {
    out = {{.id = kPadId, .name = "Script pad", .info = {.type = PadType::kX360},
            .identity = {.xinput_slot = 0}}};
  }

  rex::Result<PadState> GetDeviceState(PadDeviceID id) override {
    if (id != kPadId) {
      return Missing<PadState>();
    }
    const double now = std::chrono::duration<double>(Clock::now() - start_).count();
    PadState state{};
    for (auto& event : events_) {
      if (now >= event.start_s && now < event.end_s) {
        if (!event.logged) {
          REXLOG_INFO("script pad: t={:.3f}s press {}", now, event.combo);
          event.logged = true;
        }
        Merge(state, event.state);
      }
    }
    return state;
  }

  rex::Result<PadCapabilities> GetDeviceCapabilities(PadDeviceID id) override {
    if (id != kPadId) {
      return Missing<PadCapabilities>();
    }
    PadCapabilities caps{};
    for (const auto& token : kTokens) {
      caps.supported.buttons |= token.state.buttons;
    }
    caps.supported.left_trigger = 255;
    caps.supported.right_trigger = 255;
    caps.supported.thumb_lx = 32767;
    caps.supported.thumb_ly = 32767;
    return caps;
  }

  rex::Result<void> SetDeviceVibration(PadDeviceID id, const PadVibration&) override {
    return id == kPadId ? rex::Ok() : Missing<void>();
  }

 private:
  template <typename T>
  static rex::Result<T> Missing() {
    return rex::Err<T>(rex::ErrorCategory::kNotFound, "Unknown script pad device");
  }

  void LoadScript(const char* path) {
    std::ifstream input(path);
    if (!input) {
      REXLOG_ERROR("script pad: cannot open {}", path);
      return;
    }

    std::vector<Event> parsed;
    std::string line;
    size_t line_number = 0;
    while (std::getline(input, line)) {
      ++line_number;
      std::istringstream fields(line.substr(0, line.find('#')));
      fields >> std::ws;
      if (fields.eof()) {
        continue;
      }
      Event event;
      if (!ParseEvent(fields, event)) {
        REXLOG_ERROR("script pad: {}:{} invalid event", path, line_number);
        return;
      }
      parsed.push_back(std::move(event));
    }
    if (input.bad()) {
      REXLOG_ERROR("script pad: read failed for {}", path);
      return;
    }
    events_ = std::move(parsed);
    REXLOG_INFO("script pad: {} events from {}", events_.size(), path);
  }

  std::vector<Event> events_;
  Clock::time_point start_;
};

std::unique_ptr<rex::IDriver> CreateScriptPad() {
  return std::make_unique<ScriptPadDriver>();
}

}  // namespace

rex::IInterface* ScriptPadModule::QueryInterface(std::string_view name, rex::u32 version) {
  return rex::FindModuleInterface<rex::IDriverModule>(*this, name, version);
}

std::span<const rex::DriverRegistration> ScriptPadModule::GetDrivers() const {
  static constexpr rex::DriverRegistration drivers[] = {
      {rex::DriverType::kInput, kScriptPadDriverName, {}, &CreateScriptPad},
  };
  return drivers;
}

}  // namespace zeroday
