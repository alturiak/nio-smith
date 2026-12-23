# The bot as a systemd service on NixOS, see docs/SETUP.md. In line with packaging/debian/nio-smith.service
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services.nio-smith;
  package = cfg.package.override { inherit (cfg) extraPythonPackages; };
  environment = {
    NIO_SMITH_CONFIG_DIR = cfg.configDir;
    NIO_SMITH_DATA_DIR = "/var/lib/nio-smith";
  }
  // lib.optionalAttrs (cfg.pluginDirs != [ ]) {
    NIO_SMITH_PLUGIN_DIRS = lib.concatStringsSep ":" cfg.pluginDirs;
  };
in
{
  options.services.nio-smith = {
    enable = lib.mkEnableOption "nio-smith, a modular Matrix bot";

    package = lib.mkOption {
      type = lib.types.package;
      description = "The nio-smith package to run.";
    };

    configDir = lib.mkOption {
      type = lib.types.str;
      default = "/etc/nio-smith";
      description = ''
        The folder with `config.yaml` and `plugins/<name>/<name>.yaml`. It isn't managed by Nix, as it holds the bot's
        password, which every user of the system could read in the Nix store. The bot starts once `config.yaml` exists.
      '';
    };

    pluginDirs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "/opt/nio-smith-plugins" ];
      description = "Folders with other plugins. The service can't read `/home`.";
    };

    extraPythonPackages = lib.mkOption {
      type = lib.types.functionTo (lib.types.listOf lib.types.package);
      default = ps: [ ];
      defaultText = lib.literalExpression "ps: [ ]";
      example = lib.literalExpression "ps: [ ps.tabulate ]";
      description = "Python packages other plugins need.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.users.nio-smith = {
      isSystemUser = true;
      group = "nio-smith";
      home = "/var/lib/nio-smith";
    };
    users.groups.nio-smith = { };

    systemd.tmpfiles.rules = [ "d ${cfg.configDir} 0750 root nio-smith -" ];

    # run as the bot's user with its folders, e.g. nio-smith-admin --show-recovery-key
    environment.systemPackages = [
      # with the samples of the configuration in /run/current-system/sw/share/nio-smith
      package
      (pkgs.writeShellScriptBin "nio-smith-admin" ''
        cd /var/lib/nio-smith
        exec ${pkgs.util-linux}/bin/runuser -u nio-smith -- env ${
          lib.escapeShellArgs (lib.mapAttrsToList (name: value: "${name}=${value}") environment)
        } ${lib.getExe package} "$@"
      '')
    ];

    environment.pathsToLink = [ "/share/nio-smith" ];

    systemd.services.nio-smith = {
      description = "nio-smith, a modular Matrix bot";
      documentation = [ "https://code.pack.rocks/alturiak/nio-smith" ];
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      wantedBy = [ "multi-user.target" ];
      unitConfig.ConditionPathExists = "${cfg.configDir}/config.yaml";
      environment = environment // {
        PYTHONUNBUFFERED = "1";
      };
      serviceConfig = {
        Type = "exec";
        User = "nio-smith";
        Group = "nio-smith";
        ExecStart = lib.getExe package;
        StateDirectory = "nio-smith";
        StateDirectoryMode = "0700";
        WorkingDirectory = "/var/lib/nio-smith";
        Restart = "on-failure";
        RestartSec = 30;
        UMask = "0077";

        CapabilityBoundingSet = "";
        LockPersonality = true;
        NoNewPrivileges = true;
        PrivateDevices = true;
        PrivateTmp = true;
        ProtectClock = true;
        ProtectControlGroups = true;
        ProtectHome = true;
        ProtectHostname = true;
        ProtectKernelLogs = true;
        ProtectKernelModules = true;
        ProtectKernelTunables = true;
        ProtectSystem = "strict";
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
          "AF_NETLINK"
        ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        SystemCallArchitectures = "native";
      };
    };
  };
}
