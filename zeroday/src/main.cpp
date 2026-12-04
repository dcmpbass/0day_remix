// v1.03 — zeroday title app: with ZERODAY_FRAME_DUMP set, turns on resolve readback (gpu.xenos.readback_resolve = fast,
//         title layer, so a flag or config file still wins) for the PNG frame dump in frame_dump.cpp.
//         v1.02: real controllers through SDL3; with ZERODAY_PAD_SCRIPT set, the scripted pad comes first
//         (user 0, so tests stay reproducible) and real pads still work as further users. v1.01 forced the scripted pad only.

#include <cstdlib>

#include <rex/app/title_app.h>
#include <rex/hid/input_system.h>

#include "generated/default/zeroday_init.h"
#include "script_pad.h"

class ZerodayApp : public rex::app::TitleApp {
 public:
  ZerodayApp() : TitleApp("zeroday", kPPCImageConfig) {}

 protected:
  void OnRegisterModules(std::vector<rex::IModule*>& modules) override {
    TitleApp::OnRegisterModules(modules);
    modules.push_back(&pad_module_);
  }

  rex::Result<void> OnConfigure(rex::SettingsRegistry& settings) override {
    REX_TRY_VOID(TitleApp::OnConfigure(settings));
    if (const char* dump = std::getenv("ZERODAY_FRAME_DUMP"); dump && *dump) {
      // The frame dump reads the front buffer from guest memory, which only resolve readback fills.
      REX_TRY_VOID(settings.SetText(rex::SettingLayer::kTitle, "gpu.xenos.readback_resolve", "fast"));
    }
    const char* script = std::getenv("ZERODAY_PAD_SCRIPT");
    if (!script || !*script) {
      return {};  // the SDK default (hid.drivers = sdl3): real controllers only
    }
    const std::string drivers = std::string(zeroday::kScriptPadDriverName) + ",sdl3";
    return GetInput().GetSettings().drivers.SetText(rex::SettingLayer::kTitle, drivers);
  }

 private:
  zeroday::ScriptPadModule pad_module_;
};

REX_TITLE_APP(ZerodayApp)
