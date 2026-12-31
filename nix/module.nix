{ config, lib, pkgs, ... }:
let
  cfg = config.services.tp72notes;
in
{
  options.services.tp72notes = {
    enable = lib.mkEnableOption "turning TP-7 voice notes into daily notes when it is plugged in";
    user = lib.mkOption {
      type = lib.types.str;
      description = "User it runs as: needs an SSH key that can push to the notes repo, and may have ~/.config/openrouter/api_key.";
    };
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
    };
  };

  config = lib.mkIf cfg.enable {
    # Both USB modes have the same ids. The service runs until the TP-7 is unplugged, so the reconnect when it changes
    # mode doesn't start another run. The second rule opens its MIDI port, which takes the switch to file transfer mode.
    services.udev.extraRules = ''
      ACTION!="remove", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="2367", ATTR{idProduct}=="0019", MODE="0660", GROUP="users", TAG+="systemd", ENV{SYSTEMD_WANTS}+="tp72notes.service"
      ACTION!="remove", SUBSYSTEM=="sound", KERNEL=="midiC*", ATTRS{idVendor}=="2367", ATTRS{idProduct}=="0019", MODE="0660", GROUP="users"
    '';

    environment.systemPackages = [ cfg.package ];

    systemd.services.tp72notes = {
      description = "Turn TP-7 voice notes into daily notes";
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      # go is for the notes repo's pre-commit hook, which collects tasks into todo.md.
      path = [ pkgs.git pkgs.openssh pkgs.go ];
      serviceConfig = {
        User = cfg.user;
        Group = "users";
        ExecStart = "${lib.getExe' cfg.package "tp72notes"} --until-unplugged";
      };
    };
  };
}
