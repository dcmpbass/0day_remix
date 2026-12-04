// v1.00 — ReXGlue HID module for the ZERODAY_PAD_SCRIPT virtual controller.
#pragma once

#include <rex/driver_module.h>

namespace zeroday {

inline constexpr std::string_view kScriptPadDriverName = "script_pad";

class ScriptPadModule final : public rex::IModule, public rex::IDriverModule {
 public:
  REX_MODULE_SERVES(::rex::IDriverModule)

  std::string_view GetName() const override { return "rexhid-script_pad"; }
  rex::Result<void> Connect(rex::IInterfaceFactory&) override { return {}; }
  void Disconnect() override {}
  rex::Result<void> Init() override { return {}; }
  void Shutdown() override {}
  rex::IInterface* QueryInterface(std::string_view name, rex::u32 version) override;
  std::span<const rex::DriverRegistration> GetDrivers() const override;
};

}  // namespace zeroday
