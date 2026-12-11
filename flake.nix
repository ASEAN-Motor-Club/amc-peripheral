{
  description = "amc-peripheral flake using uv2nix";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
    flake-parts.url = "github:hercules-ci/flake-parts";

    git-hooks-nix = {
      url = "github:cachix/git-hooks.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    sharry = {
      url = "github:eikek/sharry";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = inputs @ {
    flake-parts,
    self,
    ...
  }:
    flake-parts.lib.mkFlake {inherit inputs;} {
      imports = [
        inputs.git-hooks-nix.flakeModule
      ];

      systems = ["x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin"];

      perSystem = {
        config,
        self',
        inputs',
        pkgs,
        system,
        ...
      }: let
        inherit (inputs.nixpkgs) lib;
        workspace = inputs.uv2nix.lib.workspace.loadWorkspace {workspaceRoot = ./.;};

        overlay = workspace.mkPyprojectOverlay {
          sourcePreference = "wheel";
        };

        editableOverlay = workspace.mkEditablePyprojectOverlay {
          root = "$REPO_ROOT";
        };

        # Override for packages missing build-system metadata in uv.lock
        # See: https://pyproject-nix.github.io/uv2nix/overriding/index.html
        pyprojectOverrides = final: prev: {
          pypika = prev.pypika.overrideAttrs (old: {
            nativeBuildInputs =
              (old.nativeBuildInputs or [])
              ++ [
                (final.resolveBuildSystem {setuptools = [];})
              ];
          });
        };

        pythonSet =
          (pkgs.callPackage inputs.pyproject-nix.build.packages {
            python = pkgs.python312;
          }).overrideScope
          (
            lib.composeManyExtensions [
              inputs.pyproject-build-systems.overlays.wheel
              overlay
              pyprojectOverrides
            ]
          );
      in {
        # Pre-commit/pre-push hooks configuration
        # Note: hooks use a separate non-editable virtualenv (pythonSet) because:
        # - Hooks run outside the shell context, need stable Nix store paths
        # - DevShell uses editableOverlay which requires $REPO_ROOT (not available in hooks)
        pre-commit.settings = let
          hookVirtualenv = pythonSet.mkVirtualEnv "amc-peripheral-hook-env" workspace.deps.all;
        in {
          hooks = {
            # Built-in ruff hooks
            ruff = {
              enable = true;
              stages = ["pre-push"];
            };

            # Disable pyrefly hook (too noisy, use manually instead)
            pyrefly = {
              enable = false;
            };
          };
        };

        devShells.default = let
          editablePythonSet = pythonSet.overrideScope editableOverlay;
          virtualenv = editablePythonSet.mkVirtualEnv "amc-peripheral-dev-env" workspace.deps.all;
        in
          pkgs.mkShell {
            packages =
              [
                virtualenv
                pkgs.uv
                pkgs.ffmpeg
                pkgs.pkg-config
                pkgs.gh
              ]
              ++ config.pre-commit.settings.enabledPackages;
            env = {
              UV_NO_SYNC = "1";
              UV_PYTHON = editablePythonSet.python.interpreter;
              UV_PYTHON_DOWNLOADS = "never";
            };
            shellHook = ''
              unset PYTHONPATH
              export REPO_ROOT=$(git rev-parse --show-toplevel)
              ${config.pre-commit.installationScript}
            '';
          };

        packages.default = pythonSet.mkVirtualEnv "amc-peripheral-env" workspace.deps.default;
      };

      flake = {
        nixosModules.default = {
          config,
          lib,
          pkgs,
          ...
        }: let
          cfg = config.services.amc-peripheral;
          # Services resolve this stable symlink at start time. CI publishes a
          # new Nix closure and flips the link without a nixos-rebuild; the
          # flake package remains the first-boot fallback.
          releaseBin = name:
            pkgs.writeShellScript "amc-workshop-release-${name}" ''
              release="${cfg.workshop.releaseRoot}/bin/${name}"
              if [ -x "$release" ]; then
                exec "$release" "$@"
              fi
              exec "${self.packages.${pkgs.system}.default}/bin/${name}" "$@"
            '';
          # The SvelteKit dashboard ships from the separate amc-dashboard
          # repo's release pipeline, not from this flake. The unit executes
          # this stable symlink and fails loudly (vhost stays 502) until a
          # release has actually been published — no fake fallback build.
          dashboardRelease = "/var/lib/amc-dashboard-releases/current";
          dashboardNode = pkgs.writeShellScript "amc-dashboard-release" ''
            release="${dashboardRelease}/build/index.js"
            if [ -f "$release" ]; then
              exec "${pkgs.nodejs_22}/bin/node" "$release"
            fi
            echo "amc-dashboard-web: no release at $release" >&2
            exit 1
          '';
        in {
          imports = [
            ./radio/liquidsoap.nix
            inputs.sharry.nixosModules.default
          ];

          options.services.amc-peripheral = {
            enable = lib.mkEnableOption "AMC Peripheral Services";
            environmentFile = lib.mkOption {
              type = lib.types.path;
              description = "Path to the environment file containing secrets.";
            };
            cookiesPath = lib.mkOption {
              type = lib.types.path;
              description = "Path to the cookies file.";
            };
            dbPath = lib.mkOption {
              type = lib.types.str;
              # On the system disk (vda), not /var/lib/data (vdb): the vdb
              # volume stalls under write pressure and froze the radio bot's
              # request bookkeeping. Only the DB moves — the media cache
              # stays on vdb.
              default = "/var/lib/amc-bots/radio/radio.db";
              description = "Path to the sqlite database.";
            };

            # Icecast streaming server
            icecast = {
              admin.password = lib.mkOption {
                type = lib.types.str;
                description = "Icecast admin password.";
              };
              source.password = lib.mkOption {
                type = lib.types.str;
                default = "hackme";
                description = "Icecast source password.";
              };
              listen.port = lib.mkOption {
                type = lib.types.port;
                default = 8000;
                description = "Port Icecast listens on.";
              };
              listen.address = lib.mkOption {
                type = lib.types.str;
                default = "0.0.0.0";
                description = "Address Icecast binds to.";
              };
              tls = {
                enable = lib.mkOption {
                  type = lib.types.bool;
                  default = true;
                  description = "Enable a native TLS (HTTPS) listen socket on Icecast.";
                };
                port = lib.mkOption {
                  type = lib.types.port;
                  default = 8443;
                  description = "Port Icecast serves the TLS (HTTPS) stream on.";
                };
                certFile = lib.mkOption {
                  type = lib.types.str;
                  default = "/var/lib/icecast/radio.combined.pem";
                  description = "Combined PEM (public+private key) Icecast reads for TLS.";
                };
              };
            };

            # Nginx vhost domains
            nginx.domains = {
              radio = lib.mkOption {
                type = lib.types.str;
                default = "radio.aseanmotorclub.com";
                description = "Domain for the radio web UI.";
              };
              share = lib.mkOption {
                type = lib.types.str;
                default = "share.aseanmotorclub.com";
                description = "Domain for Sharry file sharing.";
              };
              gov = lib.mkOption {
                type = lib.types.str;
                default = "gov.aseanmotorclub.com";
                description = "Domain for the government portal.";
              };
              mods = lib.mkOption {
                type = lib.types.str;
                default = "mods.aseanmotorclub.com";
                description = "Domain for the tire mod creator web app.";
              };
              docs = lib.mkOption {
                type = lib.types.str;
                default = "docs.aseanmotorclub.com";
                description = "Domain for the documentation site (Starlight).";
              };
              bridge = lib.mkOption {
                type = lib.types.str;
                default = "bridge.aseanmotorclub.com";
                description = "Domain for the UE4SS dev bridge hub.";
              };
            };

            # Radio web UI package
            radioWeb.package = lib.mkOption {
              type = lib.types.package;
              default = (import ./radio-web {inherit pkgs;}).package;
              description = "Radio web UI static build package.";
            };

            # Code web UI package (OpenCode Discord Activity wrapper)
            codeWeb.package = lib.mkOption {
              type = lib.types.package;
              default = (import ./code-web {inherit pkgs;}).package;
              description = "Code web UI static build package (Discord Activity).";
            };

            # Government portal static site
            govWeb.package = lib.mkOption {
              type = lib.types.package;
              default = (import ./gov-web {inherit pkgs;}).package;
              description = "Government portal static build package.";
            };

            # Tire mod creator static site
            tireWeb.package = lib.mkOption {
              type = lib.types.package;
              default = (import ./tire-web {inherit pkgs;}).package;
              description = "Tire mod creator static build package.";
            };

            # Documentation site (Starlight) static build
            docsWeb.package = lib.mkOption {
              type = lib.types.package;
              default = (import ./docs-web {inherit pkgs;}).package;
              description = "Documentation site (Starlight) static build package.";
            };

            # Workshop browser (read-only over the scraper SQLite DB)
            workshop = {
              enable = lib.mkEnableOption "Motor Town workshop browser";
              sourceDb = lib.mkOption {
                type = lib.types.str;
                default = "/var/lib/amc-workshop/source.db";
                description = ''
                  Workshop scrape database. Written only by
                  amc-workshop-sync, opened read-only by everything else.
                '';
              };
              viewerRoot = lib.mkOption {
                type = lib.types.str;
                default = "/var/www/www.aseanmotorclub.com/vehicles";
                description = "Deployed Three.js viewer root.";
              };
              releaseRoot = lib.mkOption {
                type = lib.types.str;
                default = "/var/lib/amc-workshop-releases/current";
                description = ''
                  Stable symlink to the current workshop release. CI flips this
                  to a Nix store path; services fall back to the flake package
                  when it is missing.
                '';
              };
              port = lib.mkOption {
                type = lib.types.port;
                default = 7003;
                description = "Loopback port for the workshop web process.";
              };
              publicHost = lib.mkOption {
                type = lib.types.str;
                default = "www.aseanmotorclub.com";
                description = "Existing nginx virtual host that serves the workshop subpath.";
              };
              publicScheme = lib.mkOption {
                type = lib.types.str;
                default = "https";
                description = "Scheme used to reach the workshop from the snapshot worker.";
              };
              aliasHost = lib.mkOption {
                type = lib.types.str;
                default = "workshop.aseanmotorclub.com";
                description = "Optional alias hostname that redirects to the workshop subpath.";
              };
              user = lib.mkOption {
                type = lib.types.str;
                default = "hermes";
                description = "User that can read the scraper database.";
              };
              group = lib.mkOption {
                type = lib.types.str;
                default = "hermes";
                description = "Group of the workshop service.";
              };
              environmentFile = lib.mkOption {
                type = lib.types.nullOr lib.types.path;
                default = null;
                description = ''
                  Environment file with the Discord SSO settings
                  (AMC_WORKSHOP_DISCORD_CLIENT_ID, ..._CLIENT_SECRET,
                  AMC_WORKSHOP_SESSION_SECRET, optional
                  AMC_WORKSHOP_DISCORD_GUILD_ID and AMC_WORKSHOP_PLAYER_DSN).
                  Without it the site runs anonymously: no sign-in link.
                '';
              };
              viewerOrigin = {
                enable = lib.mkEnableOption ''
                  private viewer origin (viewer assets plus proxied workshop
                  API) so snapshot renderers on other machines do not have to
                  pull assets through the public edge
                '';
                bind = lib.mkOption {
                  type = lib.types.str;
                  default = "0.0.0.0";
                  description = ''
                    Address the private viewer origin binds to. With the
                    default the port is only opened on tailscale0.
                  '';
                };
                port = lib.mkOption {
                  type = lib.types.port;
                  default = 7004;
                  description = "Port for the private viewer origin.";
                };
                renderUrl = lib.mkOption {
                  type = lib.types.nullOr lib.types.str;
                  default = null;
                  description = ''
                    Address remote renderers use to reach the viewer origin,
                    e.g. "http://100.64.0.10:7004". Defaults to
                    http://<bind>:<port>, which is only right for a loopback
                    or specific-interface bind.
                  '';
                };
              };
              snapshotRemoteUrl = lib.mkOption {
                type = lib.types.nullOr lib.types.str;
                default = null;
                description = ''
                  Optional remote render agent (POST /render -> PNG) used when
                  it is reachable. The local SwiftShader browser stays in place
                  as the fallback, so an offline desktop only slows renders
                  down instead of stalling the queue.
                '';
              };
            };

            # Sharry file sharing service
            sharry = {
              enable = lib.mkEnableOption "Sharry file sharing service";
              baseUrl = lib.mkOption {
                type = lib.types.str;
                default = "https://share.aseanmotorclub.com";
                description = "External URL where Sharry is accessible.";
              };
              bindPort = lib.mkOption {
                type = lib.types.port;
                default = 9090;
                description = "Port Sharry binds to locally.";
              };
            };

            # Player dashboard (SvelteKit adapter-node, behind nginx)
            dashboard = {
              enable = lib.mkEnableOption "AMC player dashboard web app";
              environmentFile = lib.mkOption {
                type = lib.types.nullOr lib.types.path;
                default = null;
                description = ''
                  Optional environment file holding SESSION_SECRET (plus the
                  app's non-public configuration). Null keeps the unit
                  evaluable before the owner has created the agenix secret.
                '';
              };
              port = lib.mkOption {
                type = lib.types.port;
                default = 7010;
                description = "Loopback port for the dashboard web process.";
              };
              publicUrl = lib.mkOption {
                type = lib.types.str;
                default = "https://dashboard.aseanmotorclub.com";
                description = "Public HTTPS origin the app is served at.";
              };
            };
          };

          config = lib.mkIf cfg.enable {
            # Apply Sharry's overlay to make pkgs.sharry available, and the
            # icecast 2.5.0 overlay (+vendored libigloo) so the radio's :8443
            # native-TLS burst-on-connect race is fixed (see
            # docs/icecast-2.5-upgrade-handoff.md). This keeps nixpkgs pinned.
            nixpkgs.overlays = [
              inputs.sharry.overlays.default
              (import ./nix/overlay/icecast-2.5.nix)
            ];

            # Stable symlinks for static web packages so nginx config
            # doesn't change on every rebuild (prevents unnecessary reloads)
            # Sharry data dirs are merged into the same rules list to avoid
            # duplicate attribute definitions.
            systemd.tmpfiles.rules =
              [
                "d /var/www/nix-static 0755 root root -"
                "L+ /var/www/nix-static/radio-web - - - - ${cfg.radioWeb.package}"
                "L+ /var/www/nix-static/gov-web - - - - ${cfg.govWeb.package}"
                "L+ /var/www/nix-static/tire-web - - - - ${cfg.tireWeb.package}"
                "L+ /var/www/nix-static/code-web - - - - ${cfg.codeWeb.package}"
                "L+ /var/www/nix-static/docs-web - - - - ${cfg.docsWeb.package}"
              ]
              ++ lib.optionals cfg.workshop.enable [
                "d /var/lib/amc-workshop-releases 0755 root root -"
              ]
              ++ lib.optionals cfg.dashboard.enable [
                "d /var/lib/amc-dashboard-releases 0755 root root -"
              ]
              ++ lib.optionals cfg.sharry.enable [
                "d /var/lib/sharry 0750 sharry sharry -"
                "d /var/lib/sharry/files 0750 sharry sharry -"
              ]
              ++ lib.optionals cfg.icecast.tls.enable [
                "d ${builtins.dirOf cfg.icecast.tls.certFile} 0755 root root -"
              ];

            # Icecast streaming server
            services.icecast = {
              enable = true;
              hostname = "aseanmotorclub.com";
              admin.password = cfg.icecast.admin.password;

              listen.address = cfg.icecast.listen.address;
              listen.port = cfg.icecast.listen.port;

              extraConf = ''
                <location>ASEAN Motor Club</location>
                <admin>admin@aseanmotorclub.com</admin>

                <limits>
                  <clients>500</clients>
                  <sources>3</sources>
                  <queue-size>1048576</queue-size>
                  <client-timeout>30</client-timeout>
                  <header-timeout>15</header-timeout>
                  <source-timeout>30</source-timeout>
                  <burst-on-connect>1</burst-on-connect>
                  <burst-size>65536</burst-size>
                </limits>

                <mount>
                  <mount-name>/stream</mount-name>
                  <username>source</username>
                  <password>${cfg.icecast.source.password}</password>
                  <max-listeners>500</max-listeners>
                  <public>1</public>
                  <stream-name>ASEAN Motor Club Radio</stream-name>
                  <stream-description>Your home for automotive enthusiasm in Southeast Asia</stream-description>
                  <stream-url>https://aseanmotorclub.com/radio</stream-url>
                  <genre>Automotive</genre>
                  <fallback-mount>/fallback</fallback-mount>
                  <fallback-override>1</fallback-override>
                </mount>


                <mount>
                  <mount-name>/stream.opus</mount-name>
                  <username>source</username>
                  <password>${cfg.icecast.source.password}</password>
                  <max-listeners>500</max-listeners>
                  <public>1</public>
                  <stream-name>ASEAN Motor Club Radio (Opus)</stream-name>
                  <stream-description>Your home for automotive enthusiasm in Southeast Asia</stream-description>
                  <stream-url>https://aseanmotorclub.com/radio</stream-url>
                  <genre>Automotive</genre>
                </mount>

                <mount>
                  <mount-name>/fallback</mount-name>
                  <username>source</username>
                  <password>${cfg.icecast.source.password}</password>
                  <hidden>1</hidden>
                </mount>

                ${lib.optionalString cfg.icecast.tls.enable ''
                  <paths>
                    <ssl-certificate>${cfg.icecast.tls.certFile}</ssl-certificate>
                  </paths>

                  <listen-socket>
                    <port>${toString cfg.icecast.tls.port}</port>
                    <bind-address>${cfg.icecast.listen.address}</bind-address>
                    <ssl>1</ssl>
                  </listen-socket>

                  <http-headers>
                    <header name="Access-Control-Allow-Origin" value="*" />
                  </http-headers>
                ''}
              '';
            };

            # Icecast native TLS: combine ACME's separate cert+key into a single
            # PEM (Icecast's <ssl-certificate> wants both in one file) and make it
            # readable by the user Icecast drops to (nobody). Runs as root via
            # preStart (the icecast unit has no User= override), so it can read
            # /var/lib/acme and write the combined file before Icecast starts.
            systemd.services.icecast.preStart = lib.mkIf cfg.icecast.tls.enable (lib.mkAfter ''
              ${pkgs.coreutils}/bin/mkdir -p "$(dirname ${cfg.icecast.tls.certFile})"
              if [ -r /var/lib/acme/${cfg.nginx.domains.radio}/fullchain.pem ] \
                 && [ -r /var/lib/acme/${cfg.nginx.domains.radio}/key.pem ]; then
                ${pkgs.coreutils}/bin/cat \
                  /var/lib/acme/${cfg.nginx.domains.radio}/fullchain.pem \
                  /var/lib/acme/${cfg.nginx.domains.radio}/key.pem \
                  > ${cfg.icecast.tls.certFile}
                ${pkgs.coreutils}/bin/chown nobody:nogroup ${cfg.icecast.tls.certFile}
                ${pkgs.coreutils}/bin/chmod 600 ${cfg.icecast.tls.certFile}
              fi
            '');

            # Rebuild the combined PEM + restart Icecast only when ACME actually
            # renews the radio cert. Watch full.pem with PathModified (written
            # last during renewal, after fullchain.pem and key.pem) so routine
            # `chmod 640 out/*` from no-op ACME runs does not trigger IN_ATTRIB,
            # and compare bytes before restarting Icecast as a second guard.
            systemd.paths.icecast-cert-refresh = lib.mkIf cfg.icecast.tls.enable {
              description = "Rebuild Icecast TLS bundle on ACME renewal";
              wantedBy = ["multi-user.target"];
              pathConfig.PathModified = "/var/lib/acme/${cfg.nginx.domains.radio}/full.pem";
            };
            systemd.services.icecast-cert-refresh = lib.mkIf cfg.icecast.tls.enable {
              description = "Client for icecast-cert-refresh.path";
              wants = ["icecast.service"];
              after = ["icecast.service"];
              serviceConfig.Type = "oneshot";
              script = ''
                set -euo pipefail
                tmp="${cfg.icecast.tls.certFile}.tmp"
                trap '${pkgs.coreutils}/bin/rm -f "$tmp"' EXIT
                umask 077
                ${pkgs.coreutils}/bin/cat \
                  /var/lib/acme/${cfg.nginx.domains.radio}/fullchain.pem \
                  /var/lib/acme/${cfg.nginx.domains.radio}/key.pem \
                  > "$tmp"
                if [ -f ${cfg.icecast.tls.certFile} ] && ${pkgs.diffutils}/bin/cmp -s "$tmp" ${cfg.icecast.tls.certFile}; then
                  exit 0
                fi
                ${pkgs.coreutils}/bin/chown nobody:nogroup "$tmp"
                ${pkgs.coreutils}/bin/chmod 600 "$tmp"
                ${pkgs.coreutils}/bin/mv -f "$tmp" ${cfg.icecast.tls.certFile}
                ${pkgs.systemd}/bin/systemctl restart icecast.service
              '';
            };

            # Sharry file sharing — Nginx vhost
            services.nginx.virtualHosts.${cfg.nginx.domains.share} = {
              enableACME = true;
              forceSSL = true;
              locations."/" = {
                proxyPass = "http://127.0.0.1:${toString cfg.sharry.bindPort}";
                extraConfig = ''
                  proxy_http_version 1.1;
                  proxy_set_header Upgrade $http_upgrade;
                  proxy_set_header Connection "upgrade";
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
                  proxy_set_header X-Forwarded-Proto $scheme;
                  proxy_buffering off;
                  client_max_body_size 105M;
                  proxy_send_timeout 300s;
                  proxy_read_timeout 300s;
                  send_timeout 300s;
                '';
              };
              # Cloudflare applies its default 4h static TTL to /sw.js and the
              # upstream service worker is cache-first with a fixed cache name
              # and no pruning. After a sharry upgrade, browsers can keep
              # running the stale webapp for hours (silent dead UI — e.g. the
              # signup page swallowing failed requests). Force revalidation.
              locations."= /sw.js" = {
                proxyPass = "http://127.0.0.1:${toString cfg.sharry.bindPort}";
                extraConfig = ''
                  proxy_set_header Host $host;
                  add_header Cache-Control "no-cache" always;
                '';
              };
            };

            # Radio ASEAN Web Interface (Discord Activity)
            services.nginx.virtualHosts.${cfg.nginx.domains.radio} = {
              enableACME = true;
              forceSSL = true;
              locations."/" = {
                root = "/var/www/nix-static/radio-web";
                tryFiles = "$uri $uri/index.html /index.html";
                extraConfig = ''
                  add_header Cache-Control "public, max-age=3600";
                '';
              };
              locations."/api" = {
                proxyPass = "http://127.0.0.1:7001/api";
                extraConfig = ''
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
                  proxy_set_header X-Forwarded-Proto $scheme;
                '';
              };
              locations."/stream" = {
                proxyPass = "http://127.0.0.1:${toString cfg.icecast.listen.port}/stream";
                extraConfig = ''
                  proxy_http_version 1.1;
                  proxy_connect_timeout 5s;
                  proxy_read_timeout 86400s;
                  proxy_send_timeout 86400s;
                  proxy_set_header Upgrade $http_upgrade;
                  proxy_set_header Connection "keep-alive";
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
                  proxy_buffering off;
                  proxy_cache off;
                  gzip off;
                  access_log off;
                  add_header X-Accel-Buffering no;
                  add_header Access-Control-Allow-Origin "*";
                '';
              };
              # Icecast admin UI — accessible only over Tailscale
              locations."/icecast/" = {
                proxyPass = "http://127.0.0.1:${toString cfg.icecast.listen.port}/";
                extraConfig = ''
                  allow 100.64.0.0/10;
                  deny all;
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  # Rewrite absolute paths in Icecast XSL/HTML responses
                  sub_filter_types text/xml text/xsl text/html application/xhtml+xml;
                  sub_filter_once off;
                  sub_filter 'href="/' 'href="/icecast/';
                  sub_filter 'src="/' 'src="/icecast/';
                  sub_filter 'url(/' 'url(/icecast/';
                  sub_filter '="/status' '="/icecast/status';
                  sub_filter '="/admin' '="/icecast/admin';
                '';
              };
            };

            # Government Portal (static site)
            services.nginx.virtualHosts.${cfg.nginx.domains.gov} = {
              enableACME = true;
              forceSSL = true;
              locations."/" = {
                root = "/var/www/nix-static/gov-web";
                tryFiles = "$uri $uri/index.html /index.html";
                extraConfig = ''
                  add_header Cache-Control "public, max-age=3600";
                '';
              };
            };

            # Documentation site (Starlight, static)
            services.nginx.virtualHosts.${cfg.nginx.domains.docs} = {
              enableACME = true;
              forceSSL = true;
              locations."/" = {
                root = "/var/www/nix-static/docs-web";
                tryFiles = "$uri $uri/index.html /index.html";
                extraConfig = ''
                  add_header Cache-Control "public, max-age=3600";
                '';
              };
            };

            # Tire Mod Creator (static site + build API)
            services.nginx.virtualHosts.${cfg.nginx.domains.mods} = {
              enableACME = true;
              forceSSL = true;
              locations."/" = {
                root = "/var/www/nix-static/tire-web";
                tryFiles = "$uri $uri/index.html /index.html";
                extraConfig = ''
                  add_header Cache-Control "public, max-age=3600";
                '';
              };
              locations."/api" = {
                proxyPass = "http://127.0.0.1:7002/api";
                extraConfig = ''
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
                  proxy_set_header X-Forwarded-Proto $scheme;
                  proxy_read_timeout 120s;
                  client_max_body_size 50M;
                '';
              };
            };

            # UE4SS dev bridge hub.
            #
            # The mod sends its token in an X-AMC-Token header, so it never
            # appears in a URL. The path form is still accepted for older
            # clients, which is why /api/dev/ keeps access logging off: logging
            # it would put a live credential in a file that operators read
            # casually. The hub keeps its own audit table either way.
            services.nginx.virtualHosts.${cfg.nginx.domains.bridge} = {
              enableACME = true;
              forceSSL = true;
              locations."/api/dev/" = {
                proxyPass = "http://127.0.0.1:7010/api/dev/";
                extraConfig = ''
                  access_log off;
                  proxy_set_header Host $host;
                  proxy_read_timeout 60s;
                  client_max_body_size 1M;
                '';
              };
              locations."/" = {
                proxyPass = "http://127.0.0.1:7010";
                extraConfig = ''
                  access_log off;
                  proxy_set_header Host $host;
                  proxy_set_header X-Real-IP $remote_addr;
                  proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
                  proxy_set_header X-Forwarded-Proto $scheme;
                  proxy_read_timeout 60s;
                  client_max_body_size 1M;
                '';
              };
            };

            systemd.services.amc-workshop-aggregate = lib.mkIf cfg.workshop.enable {
              description = "Build AMC workshop site aggregates";
              wantedBy = ["multi-user.target"];
              after = ["network.target"];
              serviceConfig = {
                Type = "oneshot";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                TimeoutStartSec = "180";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                # WAL readers need write access to the companion -shm/-wal files,
                # even though all application connections use PRAGMA query_only.
                ReadWritePaths = [(dirOf cfg.workshop.sourceDb)];
                Environment = [
                  "AMC_WORKSHOP_DB=${cfg.workshop.sourceDb}"
                  "AMC_WORKSHOP_SITE_DB=/var/lib/amc-workshop/workshop_site.db"
                  "AMC_WORKSHOP_VIEWER_ROOT=${cfg.workshop.viewerRoot}"
                  "AMC_WORKSHOP_SNAPSHOT_ROOT=/var/lib/amc-workshop/snapshots"
                ];
                ExecStart = "${releaseBin "amc_workshop_aggregate"}";
              };
            };

            systemd.timers.amc-workshop-aggregate = lib.mkIf cfg.workshop.enable {
              wantedBy = ["timers.target"];
              timerConfig = {
                OnBootSec = "2min";
                OnUnitActiveSec = "15min";
                Unit = "amc-workshop-aggregate.service";
              };
            };

            # Sole writer of cfg.workshop.sourceDb: reads the in-game workshop
            # API. `delta` keeps it current in the background, `full` is the
            # weekly reconciliation that also tombstones removed entries.
            systemd.services.amc-workshop-sync = lib.mkIf cfg.workshop.enable {
              description = "Sync the AMC workshop source database";
              wantedBy = ["multi-user.target"];
              after = ["network-online.target"];
              wants = ["network-online.target"];
              serviceConfig = {
                Type = "oneshot";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                # A full pass re-reads every vehicle key (~2 GB, ~10 min).
                TimeoutStartSec = "3600";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                ReadWritePaths = [(dirOf cfg.workshop.sourceDb)];
                Environment = ["AMC_WORKSHOP_DB=${cfg.workshop.sourceDb}"];
                ExecStart = "${releaseBin "amc_workshop_sync"} --mode delta";
              };
            };

            systemd.timers.amc-workshop-sync = lib.mkIf cfg.workshop.enable {
              wantedBy = ["timers.target"];
              timerConfig = {
                OnBootSec = "5min";
                OnUnitActiveSec = "1h";
                RandomizedDelaySec = "300";
                Unit = "amc-workshop-sync.service";
              };
            };

            systemd.services.amc-workshop-sync-full = lib.mkIf cfg.workshop.enable {
              description = "Full reconcile of the AMC workshop source database";
              after = ["network-online.target" "amc-workshop-sync.service"];
              wants = ["network-online.target"];
              # The periodic delta must not overlap a full pass.
              conflicts = ["amc-workshop-sync.service"];
              serviceConfig = {
                Type = "oneshot";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                TimeoutStartSec = "7200";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                ReadWritePaths = [(dirOf cfg.workshop.sourceDb)];
                Environment = ["AMC_WORKSHOP_DB=${cfg.workshop.sourceDb}"];
                ExecStart = "${releaseBin "amc_workshop_sync"} --mode full";
              };
            };

            systemd.timers.amc-workshop-sync-full = lib.mkIf cfg.workshop.enable {
              wantedBy = ["timers.target"];
              timerConfig = {
                OnCalendar = "Mon *-*-* 03:00:00";
                Persistent = true;
                RandomizedDelaySec = "900";
                Unit = "amc-workshop-sync-full.service";
              };
            };

            systemd.services.amc-workshop-similarity = lib.mkIf cfg.workshop.enable {
              description = "Index AMC workshop decal similarity";
              after = ["network.target" "amc-workshop-aggregate.service"];
              serviceConfig = {
                Type = "oneshot";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                # Full archive pass is ~20 min single-threaded; do not let
                # systemd kill it halfway through a vehicle.
                TimeoutStartSec = "3600";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                ReadWritePaths = [(dirOf cfg.workshop.sourceDb)];
                Environment = [
                  "AMC_WORKSHOP_DB=${cfg.workshop.sourceDb}"
                  "AMC_WORKSHOP_SITE_DB=/var/lib/amc-workshop/workshop_site.db"
                ];
                ExecStart = "${releaseBin "amc_workshop_similarity"}";
              };
            };

            systemd.timers.amc-workshop-similarity = lib.mkIf cfg.workshop.enable {
              wantedBy = ["timers.target"];
              timerConfig = {
                OnBootSec = "12min";
                OnCalendar = "*-*-* 04:10:00";
                Persistent = true;
                Unit = "amc-workshop-similarity.service";
              };
            };

            systemd.sockets.amc-workshop-web = lib.mkIf cfg.workshop.enable {
              description = "Socket for the AMC Motor Town workshop browser";
              wantedBy = ["sockets.target"];
              listenStreams = [
                "127.0.0.1:${toString cfg.workshop.port}"
              ];
              socketConfig.Accept = false;
            };

            systemd.services.amc-workshop-web = lib.mkIf cfg.workshop.enable {
              description = "AMC Motor Town workshop browser";
              wantedBy = ["multi-user.target"];
              after = ["network.target" "amc-workshop-web.socket"];
              # No aggregate ordering or Requires: a web restart should neither
              # pull nor wait for a 10–30s aggregate rebuild. The timer refreshes
              # the site DB independently, and the web app can serve the
              # previous snapshot while that runs.
              serviceConfig = {
                Type = "simple";
                Sockets = ["amc-workshop-web.socket"];
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                Restart = "on-failure";
                RestartSec = "5";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                ReadOnlyPaths = [cfg.workshop.viewerRoot];
                ReadWritePaths = [(dirOf cfg.workshop.sourceDb)];
                Environment = [
                  "AMC_WORKSHOP_DB=${cfg.workshop.sourceDb}"
                  "AMC_WORKSHOP_SITE_DB=/var/lib/amc-workshop/workshop_site.db"
                  "AMC_WORKSHOP_VIEWER_ROOT=${cfg.workshop.viewerRoot}"
                  "AMC_WORKSHOP_SNAPSHOT_ROOT=/var/lib/amc-workshop/snapshots"
                  "AMC_WORKSHOP_PORT=${toString cfg.workshop.port}"
                  "AMC_WORKSHOP_PUBLIC_URL=${cfg.workshop.publicScheme}://${cfg.workshop.publicHost}"
                ];
                EnvironmentFile =
                  lib.optional (
                    cfg.workshop.environmentFile != null
                  )
                  cfg.workshop.environmentFile;
              };
              script = ''
                exec ${releaseBin "amc_workshop"}
              '';
            };

            systemd.services.amc-workshop-snapshots = lib.mkIf cfg.workshop.enable {
              description = "Render AMC workshop vehicle snapshots";
              wantedBy = ["multi-user.target"];
              after = ["network-online.target" "amc-workshop-web.service"];
              wants = ["network-online.target"];
              requires = ["amc-workshop-web.service"];
              serviceConfig = {
                Type = "simple";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                StateDirectory = "amc-workshop";
                StateDirectoryMode = "0750";
                UMask = "0077";
                Restart = "always";
                RestartSec = "15";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                MemoryMax = "2G";
                ReadOnlyPaths = [cfg.workshop.sourceDb cfg.workshop.viewerRoot];
                Environment = let
                  originBase =
                    if cfg.workshop.viewerOrigin.renderUrl != null
                    then cfg.workshop.viewerOrigin.renderUrl
                    else "http://${cfg.workshop.viewerOrigin.bind}:${
                      toString cfg.workshop.viewerOrigin.port
                    }";
                  # A remote renderer has to fetch the page itself, so it gets
                  # the private origin when one exists; the local browser keeps
                  # using the public URL.
                  viewerUrl =
                    if cfg.workshop.viewerOrigin.enable
                    then "${originBase}/vehicles/index.html"
                    else "${cfg.workshop.publicScheme}://${cfg.workshop.publicHost}/vehicles/index.html";
                in
                  [
                    "HOME=/var/lib/amc-workshop"
                    "AMC_WORKSHOP_SITE_DB=/var/lib/amc-workshop/workshop_site.db"
                    "AMC_WORKSHOP_SNAPSHOT_ROOT=/var/lib/amc-workshop/snapshots"
                    "AMC_WORKSHOP_VIEWER_URL=${viewerUrl}"
                    "AMC_SNAPSHOT_CHROME=${lib.getExe pkgs.chromium}"
                  ]
                  ++ lib.optional (cfg.workshop.snapshotRemoteUrl != null)
                  "AMC_SNAPSHOT_REMOTE_URL=${cfg.workshop.snapshotRemoteUrl}";
              };
              script = ''
                exec ${releaseBin "amc_workshop_snapshots"}
              '';
            };

            systemd.services.amc-workshop-viewer-origin = lib.mkIf (cfg.workshop.enable && cfg.workshop.viewerOrigin.enable) {
              description = "Private viewer origin for remote snapshot renderers";
              wantedBy = ["multi-user.target"];
              after = ["network.target" "amc-workshop-web.service"];
              requires = ["amc-workshop-web.service"];
              serviceConfig = {
                Type = "simple";
                User = cfg.workshop.user;
                Group = cfg.workshop.group;
                Restart = "always";
                RestartSec = "5";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                MemoryMax = "512M";
                ReadOnlyPaths = [cfg.workshop.viewerRoot];
                Environment = [
                  "AMC_WORKSHOP_VIEWER_ROOT=${cfg.workshop.viewerRoot}"
                  "AMC_VIEWER_ORIGIN_BIND=${cfg.workshop.viewerOrigin.bind}"
                  "AMC_VIEWER_ORIGIN_PORT=${
                    toString cfg.workshop.viewerOrigin.port
                  }"
                  "AMC_WORKSHOP_ORIGIN_UPSTREAM=http://127.0.0.1:${
                    toString cfg.workshop.port
                  }"
                ];
              };
              script = ''
                exec ${releaseBin "amc_workshop_viewer_origin"}
              '';
            };

            # The origin is a private service: keep the port off the public
            # interface and only open it on the tailnet.
            networking.firewall.interfaces."tailscale0".allowedTCPPorts =
              lib.mkIf (cfg.workshop.enable && cfg.workshop.viewerOrigin.enable)
              [cfg.workshop.viewerOrigin.port];

            services.nginx.virtualHosts.${cfg.workshop.publicHost}.locations = lib.mkIf cfg.workshop.enable {
              "/workshop" = {
                return = "301 /workshop/";
              };
              "/workshop/" = {
                proxyPass = "http://127.0.0.1:${toString cfg.workshop.port}/workshop/";
              };
              "/workshop/snapshots/" = {
                proxyPass = "http://127.0.0.1:${toString cfg.workshop.port}/workshop/snapshots/";
                extraConfig = ''
                  expires 1h;
                  add_header Cache-Control "public, max-age=3600";
                '';
              };
              # The vhost catch-all answers no-store, which forced every viewer
              # load — and every snapshot render — to re-download multi-MB GLBs
              # and textures. Viewer binaries are referenced without a version
              # query, so an immutable year would pin stale meshes after a
              # re-stage: an hour plus stale-while-revalidate collapses repeat
              # loads without wedging an asset update for long.
              "/vehicles/" = {
                root = builtins.dirOf cfg.workshop.viewerRoot;
                extraConfig = ''
                  location ~* \.(glb|gltf|bin|png|jpe?g|webp|ktx2|hdr|exr|dds|tga|woff2?|ttf|otf)$ {
                    root ${builtins.dirOf cfg.workshop.viewerRoot};
                    add_header Cache-Control "public, max-age=3600, stale-while-revalidate=86400";
                    access_log off;
                  }
                  # Documents and scripts either carry ?v=N or must revalidate
                  # so a renderer bump actually reaches clients.
                  add_header Cache-Control "no-cache";
                '';
              };
              "/api/workshop/" = {
                proxyPass = "http://127.0.0.1:${toString cfg.workshop.port}/api/workshop/";
              };
            };

            # Keep a memorable hostname working without duplicating the app.
            services.nginx.virtualHosts.${cfg.workshop.aliasHost} = lib.mkIf cfg.workshop.enable {
              enableACME = true;
              forceSSL = true;
              locations."/".return = "301 https://${cfg.workshop.publicHost}/workshop/";
            };

            # Player dashboard. Owns its loopback port (no socket activation):
            # HOST is the binding, so a misconfiguration cannot expose the
            # session-bearing app on 0.0.0.0 and bypass nginx.
            systemd.services.amc-dashboard-web = lib.mkIf cfg.dashboard.enable {
              description = "AMC player dashboard (SvelteKit adapter-node)";
              wantedBy = ["multi-user.target"];
              after = ["network.target"];
              serviceConfig = {
                Type = "simple";
                DynamicUser = true;
                StateDirectory = "amc-dashboard";
                StateDirectoryMode = "0700";
                UMask = "0077";
                Restart = "always";
                RestartSec = "5";
                ProtectSystem = "strict";
                ProtectHome = true;
                PrivateTmp = true;
                NoNewPrivileges = true;
                Environment = [
                  "HOST=127.0.0.1"
                  "PORT=${toString cfg.dashboard.port}"
                  "ORIGIN=${cfg.dashboard.publicUrl}"
                  "NODE_ENV=production"
                ];
                EnvironmentFile =
                  lib.optional (
                    cfg.dashboard.environmentFile != null
                  )
                  cfg.dashboard.environmentFile;
              };
              script = ''
                exec ${dashboardNode}
              '';
            };

            systemd.services.amc-radio = {
              wantedBy = ["multi-user.target"];
              after = ["network.target" "motortown-server.service"];
              description = "AMC Radio Service";
              # ffmpeg for yt-dlp (conversion) and LUFS tagging
              # (loudness.apply_lufs_tag runs ffmpeg/ffprobe at download
              # time so Liquidsoap's replaygain resolver never analyzes
              # tracks on the fly — an on-the-fly analysis runs on the
              # Liquidsoap clock thread and wedges the stream).
              path = [pkgs.ffmpeg];
              environment = {
                PLAYLIST_PATH = "/var/lib/radio/playlist";
                # yt-dlp 2026.11.23 requires deno >= 2.3.0; this host's deno
                # is 2.2.12, so point yt-dlp's JS solver at node 22 instead.
                YT_DLP_NODE_PATH = "${pkgs.nodejs_22}/bin/node";
                RADIO_PATH = "/var/lib/radio/";
                REQUESTS_PATH = "/var/lib/radio/requests";
                SONGS_PATH = "/var/lib/radio/songs";
                JINGLES_PATH = "/var/lib/radio/jingles";
                GOOGLE_APPLICATION_CREDENTIALS = "/var/lib/radio/adc.json";
                OPUS_PATH = "${pkgs.libopus}/lib/libopus.so";
                YT_COOKIES_PATH = "${cfg.cookiesPath}";
                RADIO_DB_PATH = "${cfg.dbPath}";
                TTS_PROVIDER = "google";
                MEMORY_DATA_DIR = "/var/lib/amc-bots/radio";
                # Annie manages the in-game announcement rotation via her
                # tools; the rotation loop itself runs in amc-bot, so point
                # this service at amc-bot's store file (single shared list).
                ANNOUNCEMENTS_DB_PATH = "/var/lib/amc-bots/bot/announcements.db";
                DEFAULT_AI_MODEL = "deepseek/deepseek-v4-flash-0731:nitro";
                # Proactive song offers for frequent requesters (the offer
                # loop lives in this cog). Set to "false" to switch off.
                SONG_OFFERS_ENABLED = "true";
                # Host Web API password (game 0.7.20+ fails closed: every
                # request carrying an empty password is rejected, which killed
                # all in-game DJ replies/announcements). Must match
                # services.motortown-server...HostWebAPIServerPassword.
                # NOTE: named GAME_SERVER_API_PASSWORD (same as amc-backend) on
                # purpose — peripheral-bots.age still declares an empty
                # GAME_API_PASSWORD, and an EnvironmentFile value overrides
                # Environment=, so the empty one would win.
                GAME_SERVER_API_PASSWORD = "hackme";
              };
              preStart = ''
                # One-time migration to /var/lib/amc-bots/radio: copy the DB
                # files from the old locations only while the destination DB
                # does not exist yet. Runs after the previous service process
                # has stopped, so sqlite WAL is already checkpointed.
                copy_once() {
                  if [ -e "$1" ] && [ ! -e "$2" ]; then cp -a "$1" "$2"; fi
                }
                for f in radio.db radio.db-wal radio.db-shm; do
                  copy_once "/var/lib/radio/$f" "/var/lib/amc-bots/radio/$f"
                done
                for f in player_memories.db player_memories.db-wal player_memories.db-shm annie_wiki.db annie_wiki.db-wal annie_wiki.db-shm; do
                  copy_once "/var/lib/data/amc-memory/$f" "/var/lib/amc-bots/radio/$f"
                done
                # announcements.db is deliberately NOT migrated: there is exactly
                # one list, amc-bot's store (see ANNOUNCEMENTS_DB_PATH above).
                # Copying a legacy file back could resurrect a months-old list.
              '';
              restartIfChanged = false;
              serviceConfig = {
                Type = "simple";
                Restart = "on-failure";
                RestartSec = "10";
                EnvironmentFile = "${cfg.environmentFile}";
              };
              script = ''
                ${self.packages.${pkgs.system}.default}/bin/amc_radio
              '';
            };

            systemd.services.amc-bot = {
              wantedBy = ["multi-user.target"];
              after = ["network.target" "motortown-server.service" "amc-radio.service"];
              description = "AMC Bot";
              environment = {
                RADIO_DB_PATH = "${cfg.dbPath}";
                GAME_DB_PATH = "/var/lib/motortown/gamedata.db";
                YT_COOKIES_PATH = "${cfg.cookiesPath}";
                YT_DLP_NODE_PATH = "${pkgs.nodejs_22}/bin/node";
                MEMORY_DATA_DIR = "/var/lib/amc-bots/bot";
                DEFAULT_AI_MODEL = "deepseek/deepseek-v4-flash-0731";
                TRANSLATION_AI_MODEL = "openai/gpt-oss-120b";
                FINANCIAL_MINISTER_ROLE_ID = "1453698145950109779";
                ECONOMY_AUDIT_CHANNEL_ID = "1402660537619320872";
                COURT_CATEGORY_ID = "1498624085217902602";
                COURT_CHANNEL_ID = "1498624125227368468";
                # Same Host Web API password as amc-radio above — the
                # announcement rotation posts through POST /chat. (Named
                # GAME_SERVER_API_PASSWORD for the EnvironmentFile reason above.)
                GAME_SERVER_API_PASSWORD = "hackme";
              };
              preStart = ''
                # One-time migration to /var/lib/amc-bots/bot (same rules as
                # amc-radio above).
                copy_once() {
                  if [ -e "$1" ] && [ ! -e "$2" ]; then cp -a "$1" "$2"; fi
                }
                for f in player_memories.db player_memories.db-wal player_memories.db-shm annie_wiki.db annie_wiki.db-wal annie_wiki.db-shm; do
                  copy_once "/var/lib/data/amc-memory-bot/$f" "/var/lib/amc-bots/bot/$f"
                done
                # announcements.db is NOT restored from the legacy location — the
                # live list is the authoritative one and nothing may re-seed it.
              '';
              restartIfChanged = false;
              serviceConfig = {
                Type = "notify";
                NotifyAccess = "all";
                Restart = "always";
                RestartSec = "10";
                CPUQuota = "80%";
                WatchdogSec = "120";
                TimeoutStopSec = "30";
                TimeoutStartSec = "120";
                EnvironmentFile = "${cfg.environmentFile}";
              };
              script = ''
                ${self.packages.${pkgs.system}.default}/bin/amc_bot
              '';
            };

            # Tire Mod Build API
            systemd.services.amc-mods = {
              wantedBy = ["multi-user.target"];
              after = ["network.target"];
              description = "AMC Tire Mod Build API";
              environment = {
                # These will be set when mt-pak-extract toolchain is packaged as a flake input.
                # For now, they default to binaries available in PATH.
                # TIRE_BUILDER_DOTNET_TOOL = "...";
                # TIRE_BUILDER_MOD_PACK = "...";
                # TIRE_BUILDER_MOD_EXPLORE = "...";
                # TIRE_BUILDER_TEMPLATES_DIR = "...";
              };
              restartIfChanged = false;
              serviceConfig = {
                Type = "simple";
                Restart = "on-failure";
                RestartSec = "10";
                DynamicUser = true;
                PrivateTmp = true;
                ProtectSystem = "strict";
                ReadWritePaths = ["/tmp"];
                EnvironmentFile = "${cfg.environmentFile}";
              };
              script = ''
                ${self.packages.${pkgs.system}.default}/bin/amc_mods
              '';
            };

            # UE4SS dev bridge hub. Relay only: it stores enrolments, issues
            # one token per approved machine, forwards code an operator wrote,
            # and keeps the audit trail. It never executes anything itself.
            systemd.services.amc-bridge = {
              wantedBy = ["multi-user.target"];
              after = ["network.target"];
              description = "AMC UE4SS Dev Bridge Hub";
              # Restart on change. It used to be false, which meant a deploy
              # rebuilt the package and left the old process running: the new
              # code was in the store and never executed, so a fix looked
              # shipped while behaviour did not change. The hub is stateless
              # beyond SQLite and reconnecting is invisible (members poll every
              # 2 s and retry on error), so a 1 s restart on deploy is cheap.
              restartIfChanged = true;
              environment = {
                AMC_BRIDGE_DB = "/var/lib/amc-bridge/bridge.db";
                AMC_BRIDGE_PORT = "7010";
                AMC_BRIDGE_MAX_RESULT = "524288";
                # Members expose their own machines; no claim-code approval step.
                AMC_BRIDGE_AUTO_APPROVE = "1";
              };
              serviceConfig = {
                Type = "simple";
                Restart = "on-failure";
                RestartSec = "5";
                DynamicUser = true;
                StateDirectory = "amc-bridge";
                PrivateTmp = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                NoNewPrivileges = true;
                # Provides AMC_BRIDGE_ADMIN_TOKEN and AMC_BRIDGE_APPROVERS.
                # Approvals fail CLOSED when the approver allowlist is empty.
                EnvironmentFile = "${cfg.environmentFile}";
              };
              script = ''
                ${self.packages.${pkgs.system}.default}/bin/amc_bridge
              '';
            };

            # Operator CLI for the dev bridge. Only this binary goes on PATH,
            # not the whole python env: operators run `amcb exec <member>` from
            # an ssh session and nothing else needs to be reachable.
            environment.systemPackages = [
              (pkgs.writeShellScriptBin "amcb" ''
                exec ${self.packages.${pkgs.system}.default}/bin/amcb "$@"
              '')
            ];

            # Malkuth Ban Trap Bot
            systemd.services.amc-ban-trap = {
              wantedBy = ["multi-user.target"];
              after = ["network.target"];
              description = "Malkuth Ban Trap Bot";
              restartIfChanged = false;
              # Non-secret config lives here as plain env vars (same pattern as
              # amc-bot's role/channel IDs). Only DISCORD_TOKEN_MALKUTH is a
              # secret and comes from the EnvironmentFile below.
              environment = {
                BAN_TRAP_CHANNEL_ID = "1529987241278177352";
                GUILD_ID = "1341775494026231859";
                # WARNING: verify these exempt role IDs before deploying — a
                # wrong value here can auto-ban staff who post in the trap.
                BAN_TRAP_ALLOWED_ROLE_IDS = "1395460420189421713,1496482029892669500";
                # AMC bot fleet, whitelisted by user ID. All OTHER bot
                # accounts posting in the trap channel get banned (spam-bot
                # escape fix 2026-09-19). Third-party bots (Patreon, Craig)
                # are deliberately NOT on this list.
                BAN_TRAP_WHITELISTED_BOT_IDS = "1342461449296936981,1359465917624352920,1375420925910057041,1456206285472010272,1456334529441697912,1529985745002037318,1533369516912803972,1537097440552034314";
                BAN_TRAP_ANNOUNCEMENT = "My apologies, but they had to go.";
                BAN_TRAP_AUTO_DELETE_ANNOUNCEMENT = "0";
                BAN_TRAP_CLEANUP_WINDOW_SECONDS = "60";
                BAN_TRAP_DELETE_DELAY_SECONDS = "5";
              };
              serviceConfig = {
                Type = "simple";
                Restart = "on-failure";
                RestartSec = "10";
                SyslogIdentifier = "amc-ban-trap";
                EnvironmentFile = "${cfg.environmentFile}";
              };
              script = ''
                ${self.packages.${pkgs.system}.default}/bin/amc_ban_trap
              '';
            };

            # Sharry file sharing service
            # NOTE: the DB must live on the local PostgreSQL — the upstream
            # module default is a demo H2 file in /tmp, which systemd-tmpfiles
            # deletes under the running server (accounts end up in an unlinked
            # inode and are lost on the next restart).
            services.sharry = lib.mkIf cfg.sharry.enable {
              enable = true;
              config = {
                base-url = cfg.sharry.baseUrl;
                bind = {
                  address = "127.0.0.1";
                  port = cfg.sharry.bindPort;
                };
                backend = {
                  # Invite-only registration: random users can't create accounts
                  # (and fill the disk). Invites are minted via the admin API:
                  #   POST /api/v2/admin/signup/newinvite {"password": "<this secret>"}
                  # -> {"success":true,"id":"<invite-key>"}; the key is single-use
                  # (deleted on use) and expires after signup.invite-time.
                  # NOTE: this secret lives in the store-rendered config
                  # (root-readable on a single-tenant host). If that ever stops
                  # being acceptable, move it to a runtime HOCON include from
                  # /run/agenix instead.
                  signup.mode = "invite";
                  signup.invite-password = "24b49bea95540cab43b7419c8b19aed87432de07920dfe92";
                  # pg_hba on this host trusts ::1 loopback TCP; verified against
                  # the running PostgreSQL 16 with sharry's bundled pgjdbc 42.7.5.
                  jdbc = {
                    url = "jdbc:postgresql://[::1]:5432/sharry";
                    user = "sharry";
                    password = "";
                  };
                  files = {
                    default-store = "filesystem";
                    stores.filesystem = {
                      enabled = true;
                      type = "file-system";
                      directory = "/var/lib/sharry/files";
                    };
                  };
                };
                webapp.chunk-size = "100M";
              };
            };

            # Provision the Sharry database/role on the local PostgreSQL
            # (list-typed NixOS options merge with any other module's config).
            services.postgresql.ensureDatabases = lib.mkIf cfg.sharry.enable ["sharry"];
            services.postgresql.ensureUsers = lib.mkIf cfg.sharry.enable [
              {
                name = "sharry";
                ensureDBOwnership = true;
              }
            ];

            # The upstream unit only waits for networking.target and sets no
            # Restart; order sharry after PostgreSQL so flyway migrations can't
            # race a not-yet-started database.
            systemd.services.sharry = lib.mkIf cfg.sharry.enable {
              after = ["postgresql.service"];
              wants = ["postgresql.service"];
            };
          };
        };
      };
    };
}
