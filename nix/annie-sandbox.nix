# NixOS module: Annie code-execution sandbox (Firecracker microVMs).
#
# Intended for the bare-metal host that owns /dev/kvm (asean-mt-server). The
# daemon listens on the Tailscale interface only and requires a bearer token from
# ragenix. Every request boots a fresh microVM with no network device, runs the
# user's program as UID 65534, and destroys the VM afterwards.
{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.services.annie-sandbox;

  startScript = pkgs.writeShellScript "annie-sandbox-start" ''
    set -eu
    export SANDBOX_API_TOKEN="$(cat "$CREDENTIALS_DIRECTORY/sandbox-token")"
    export SANDBOX_BIND_HOST="${cfg.bindHost}"
    export SANDBOX_BIND_PORT="${toString cfg.bindPort}"
    export SANDBOX_KERNEL_PATH="${cfg.kernelImage}"
    export SANDBOX_ROOTFS_PATH="${cfg.rootfsImage}"
    export SANDBOX_RUNTIME_DIR="/run/annie-sandbox"
    export SANDBOX_FIRECRACKER_BIN="${cfg.firecrackerPackage}/bin/firecracker"
    export SANDBOX_MAX_CONCURRENT="${toString cfg.maxConcurrent}"
    export SANDBOX_WARM_POOL_SIZE="${toString cfg.warmPoolSize}"
    export PATH="${lib.makeBinPath [cfg.firecrackerPackage]}"
    exec ${cfg.package}/bin/amc_sandbox
  '';
in {
  options.services.annie-sandbox = {
    enable = lib.mkEnableOption "Annie Firecracker code-execution sandbox";

    package = lib.mkOption {
      type = lib.types.package;
      description = ''
        Python environment providing the `amc_sandbox` entry point
        (amc-peripheral's default package).
      '';
    };

    firecrackerPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.firecracker;
      defaultText = lib.literalExpression "pkgs.firecracker";
      description = "Firecracker build to launch microVMs with.";
    };

    kernelImage = lib.mkOption {
      type = lib.types.path;
      description = "Guest vmlinux (see packages.annie-sandbox-kernel).";
    };

    rootfsImage = lib.mkOption {
      type = lib.types.path;
      description = "Read-only ext4 guest rootfs (see packages.annie-sandbox-rootfs).";
    };

    bindHost = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      description = ''
        Address the daemon binds to. On asean-mt-server set this to the host's
        Tailscale IPv4 address — never 0.0.0.0.
      '';
    };

    bindPort = lib.mkOption {
      type = lib.types.port;
      default = 7090;
      description = "TCP port for the sandbox HTTP API.";
    };

    tokenFile = lib.mkOption {
      type = lib.types.path;
      description = "File containing the bearer token (ragenix secret).";
    };

    maxConcurrent = lib.mkOption {
      type = lib.types.ints.positive;
      default = 2;
      description = "Maximum number of microVMs running at once.";
    };

    warmPoolSize = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 1;
      description = "Number of pre-booted standby microVMs.";
    };

    memoryMax = lib.mkOption {
      type = lib.types.str;
      # (warmPoolSize + maxConcurrent) VMs at 1024 MiB each, plus ~250 MiB for
      # the Python daemon. Keep this in step with those options or the kernel
      # OOM killer takes the daemon down with a running VM.
      default = "3328M";
      description = "systemd MemoryMax for the whole sandbox service.";
    };

    cpuQuota = lib.mkOption {
      type = lib.types.str;
      default = "150%";
      description = "systemd CPUQuota for the whole sandbox service.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.bindHost != "0.0.0.0";
        message = "services.annie-sandbox.bindHost must be a specific address (Tailscale), not 0.0.0.0.";
      }
    ];

    # The kvm group is not guaranteed to exist on a host that never enabled
    # libvirtd, and systemd fails the unit outright if SupplementaryGroups names
    # a missing group.
    users.groups.kvm = lib.mkDefault {};

    users.groups.annie-sandbox = {};
    users.users.annie-sandbox = {
      isSystemUser = true;
      group = "annie-sandbox";
      # /dev/kvm access is the only privilege the daemon needs.
      extraGroups = ["kvm"];
      home = "/var/lib/annie-sandbox";
      createHome = true;
    };

    systemd.services.annie-sandbox = {
      description = "Annie Firecracker code-execution sandbox";
      wantedBy = ["multi-user.target"];
      after = ["network-online.target" "tailscaled.service"];
      wants = ["network-online.target"];

      serviceConfig = {
        ExecStart = "${startScript}";
        User = "annie-sandbox";
        Group = "annie-sandbox";
        SupplementaryGroups = ["kvm"];
        RuntimeDirectory = "annie-sandbox";
        RuntimeDirectoryMode = "0750";
        StateDirectory = "annie-sandbox";
        LoadCredential = "sandbox-token:${cfg.tokenFile}";

        # Hard caps: the sandbox must never be able to starve the game server.
        MemoryMax = cfg.memoryMax;
        MemoryHigh = "2816M";
        CPUQuota = cfg.cpuQuota;
        Nice = 15;
        IOSchedulingClass = "idle";
        TasksMax = 128;

        Restart = "on-failure";
        RestartSec = 5;
        TimeoutStopSec = 20;

        # Firecracker needs /dev/kvm and its own runtime dir; everything else the
        # guest might want is inside the microVM, not on the host.
        PrivateTmp = true;
        ProtectHome = true;
        ProtectSystem = "strict";
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        RestrictAddressFamilies = ["AF_UNIX" "AF_INET" "AF_INET6"];
        ReadWritePaths = ["/run/annie-sandbox" "/var/lib/annie-sandbox"];
        LimitNOFILE = 4096;
      };
    };
  };
}
