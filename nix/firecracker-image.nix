# Minimal, reproducible Firecracker guest for the Annie code sandbox.
#
# Two artifacts are produced:
#
#   annie-sandbox-kernel  — a tiny x86_64 kernel with virtio-vsock / virtio-blk
#                           / ext4 / tmpfs built in and no networking device
#                           support (AF_VSOCK lives in the net core, so CONFIG_NET
#                           is on, but there is no INET/tcp-ip stack to escape
#                           through and Firecracker is launched with no NIC).
#   annie-sandbox-rootfs  — a read-only ext4 image holding the CPython closure
#                           (numpy/matplotlib/pillow/sympy), busybox, and the
#                           sandbox guest agent.
#
# The guest boots `init=/sbin/init`, which execs the guest agent; the agent is the
# only thing that ever runs as root, and it drops the user's program to UID 65534.
{
  lib,
  pkgs,
  sandboxSource, # path to amc_peripheral/sandbox (protocol.py + guest_agent.py)
}: let
  # A kernel built from an explicit config: no NIC drivers, no packet sockets,
  # everything the microVM actually needs compiled in (no module loading — the
  # rootfs is read-only and there is no /lib/modules).
  kernelConfig = ''
    CONFIG_64BIT=y
    CONFIG_X86_64=y
    CONFIG_SMP=y
    CONFIG_HZ_100=y
    CONFIG_NO_HZ=y
    CONFIG_MODULES=n
    CONFIG_BINFMT_ELF=y
    CONFIG_BINFMT_SCRIPT=y
    CONFIG_PROC_FS=y
    CONFIG_SYSFS=y
    CONFIG_TMPFS=y
    CONFIG_DEVTMPFS=y
    CONFIG_DEVTMPFS_MOUNT=y
    CONFIG_EXT4_FS=y
    CONFIG_EXT4_USE_FOR_EXT2=y
    CONFIG_BLK_DEV=y
    CONFIG_VIRTIO=y
    CONFIG_VIRTIO_PCI=y
    CONFIG_VIRTIO_MMIO=y
    CONFIG_VIRTIO_MMIO_CMDLINE_DEVICES=y
    CONFIG_VIRTIO_BLK=y
    CONFIG_VIRTIO_VSOCKETS=y
    CONFIG_VSOCKETS=y
    CONFIG_VSOCKETS_DIAG=n
    CONFIG_NET=y
    CONFIG_UNIX=y
    CONFIG_INET=n
    CONFIG_INET6=n
    CONFIG_PACKET=n
    CONFIG_NETFILTER=n
    CONFIG_WIRELESS=n
    CONFIG_ETHERNET=n
    CONFIG_PCI=y
    CONFIG_SERIAL_8250=y
    CONFIG_SERIAL_8250_CONSOLE=y
    CONFIG_PRINTK=y
    CONFIG_RANDOMIZE_BASE=n
    CONFIG_DEBUG_INFO=n
    CONFIG_KALLSYMS=y
  '';

  kernel =
    (pkgs.linuxKernel.manualConfig {
      inherit (pkgs) stdenv;
      inherit lib;
      # Reuse the nixpkgs kernel source (no hand-pinned tarball hash to rot).
      inherit (pkgs.linux_6_1) version src;
      # No module sets: everything the guest needs is compiled in.
      extraMeta.branch = "6.1";
      configfile = pkgs.writeText "annie-sandbox-kernel.config" kernelConfig;
    })
    .overrideAttrs (old: {
      # Firecracker boots an uncompressed ELF image; nixpkgs only installs the
      # compressed bzImage, so publish vmlinux from the build tree alongside it.
      postInstall = (old.postInstall or "") + ''
        install -m444 vmlinux $out/vmlinux
      '';
    });

  # Python + the scientific stack Annie is promised in the tool description.
  guestPython = pkgs.python312.withPackages (ps: [
    ps.numpy
    ps.matplotlib
    ps.pillow
    ps.sympy
  ]);

  guestTools = [
    pkgs.busybox
    pkgs.bashInteractive
  ];

  closure = pkgs.closureInfo {
    rootPaths = [guestPython] ++ guestTools;
  };

  rootfs = pkgs.runCommand "annie-sandbox-rootfs" {
    nativeBuildInputs = [pkgs.e2fsprogs pkgs.util-linux];
    # Keep the image deterministic-ish and small: 64 MiB of free space for /tmp
    # style scratch (the guest mounts tmpfs over /tmp and /workspace anyway).
    passthru.guestPython = guestPython;
  } ''
    stage=$TMPDIR/stage
    mkdir -p "$stage"/{nix/store,opt/sandbox,sbin,bin,usr/bin,proc,sys,dev,tmp,workspace/out,etc}

    while read -r p; do
      cp -a "$p" "$stage/nix/store/"
    done < ${closure}/store-paths

    # busybox backs /bin/sh (used for language="bash") and the coreutils that
    # guest_agent's PATH promises. Applets are relative symlinks inside the image.
    install -m 0755 ${pkgs.busybox}/bin/busybox "$stage/bin/busybox"
    for applet in sh ash ls cat cp mv rm mkdir rmdir ln sleep echo sed grep awk find head tail env id stat touch printf uname date true false; do
      ln -sf busybox "$stage/bin/$applet"
    done

    install -m 0644 ${sandboxSource}/protocol.py "$stage/opt/sandbox/protocol.py"
    install -m 0644 ${sandboxSource}/guest_agent.py "$stage/opt/sandbox/guest_agent.py"

    cat > "$stage/sbin/init" <<EOF
    #!${guestPython}/bin/python3
    import runpy, sys
    sys.path.insert(0, "/opt/sandbox")
    sys.argv = ["guest_agent.py"]
    runpy.run_path("/opt/sandbox/guest_agent.py", run_name="__main__")
    EOF
    chmod 0755 "$stage/sbin/init"

    echo "annie-sandbox" > "$stage/etc/hostname"

    used=$(( $(du -sk "$stage" | cut -f1) ))
    size=$(( used + 65536 ))
    truncate -s "''${size}K" image.ext4
    mkfs.ext4 -q -F -L annie-rootfs -d "$stage" image.ext4
    e2fsck -fn image.ext4 >/dev/null
    mv image.ext4 $out
  '';
in {
  inherit kernel rootfs guestPython;
}
