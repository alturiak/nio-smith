# The module on NixOS, with a homeserver: the bot logs in, joins a botmaster's room and answers there
module: {
  name = "nio-smith";

  nodes.machine =
    { pkgs, ... }:
    {
      imports = [ module ];
      virtualisation.memorySize = 2048;
      environment.systemPackages = [
        pkgs.jq
        # register_new_matrix_user
        pkgs.matrix-synapse
      ];

      services.nio-smith.enable = true;

      services.matrix-synapse = {
        enable = true;
        settings = {
          server_name = "aperture.example";
          registration_shared_secret = "the cake is a lie";
          database = {
            name = "sqlite3";
            args.database = "/var/lib/matrix-synapse/homeserver.db";
          };
          listeners = [
            {
              port = 8008;
              bind_addresses = [ "127.0.0.1" ];
              type = "http";
              tls = false;
              resources = [
                {
                  names = [ "client" ];
                  compress = false;
                }
              ];
            }
          ];
          trusted_key_servers = [ ];
        };
      };
    };

  testScript = ''
    import json
    from urllib.parse import quote

    HOMESERVER = "http://127.0.0.1:8008"


    def request(method, path, content=None, token=""):
        body = f"--json '{json.dumps(content)}'" if content is not None else ""
        header = f"-H 'Authorization: Bearer {token}'" if token else ""
        return json.loads(machine.succeed(f"curl -fsS {header} {body} -X {method} '{HOMESERVER}/_matrix/client/v3/{path}'"))


    machine.wait_for_unit("matrix-synapse.service")
    machine.wait_for_open_port(8008)

    with subtest("not started without a configuration"):
        machine.fail("systemctl is-active nio-smith.service")
        machine.succeed("test $(stat -c %U:%G:%a /etc/nio-smith) = root:nio-smith:750")

    with subtest("samples of the configuration"):
        machine.succeed("test -s /run/current-system/sw/share/nio-smith/sample.config.yaml")
        machine.succeed("test -s /run/current-system/sw/share/nio-smith/plugins/rss/rss.sample.yaml")

    for user in ("glados", "chell"):
        machine.succeed(f"register_new_matrix_user -k 'the cake is a lie' -u {user} -p {user} --no-admin {HOMESERVER}")

    config = {
        "command_prefix": "!",
        "matrix": {"user_id": "@glados:aperture.example", "user_password": "glados", "homeserver_url": HOMESERVER, "enable_encryption": True},
        "botmasters": ["@chell:aperture.example"],
        "storage": {"store_filepath": "store"},
        "plugins": {"allowlist": [], "denylist": ["sample"]},
        "logging": {"level": "INFO", "file_logging": {"enabled": False}, "console_logging": {"enabled": True}},
    }
    machine.succeed(f"install -m 640 -g nio-smith /dev/stdin /etc/nio-smith/config.yaml <<'EOF'\n{json.dumps(config)}\nEOF")
    machine.succeed("systemctl start nio-smith.service")
    machine.wait_until_succeeds("journalctl -u nio-smith -o cat | grep 'Logged in as @glados:aperture.example'", timeout=60)

    with subtest("no plugin is skipped for a missing requirement"):
        machine.fail("journalctl -u nio-smith -o cat | grep -E 'module .* is missing'")

    with subtest("the bot answers"):
        login = {"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "chell"}, "password": "chell"}
        token = request("POST", "login", login)["access_token"]
        room = quote(request("POST", "createRoom", {"invite": ["@glados:aperture.example"]}, token)["room_id"])
        machine.wait_until_succeeds("journalctl -u nio-smith -o cat | grep 'Joined !'", timeout=60)
        request("PUT", f"rooms/{room}/send/m.room.message/1", {"msgtype": "m.text", "body": "!echo This was a triumph"}, token)
        machine.wait_until_succeeds(
            f"curl -fsS -H 'Authorization: Bearer {token}' '{HOMESERVER}/_matrix/client/v3/rooms/{room}/messages?dir=b&limit=20'"
            " | jq -e '.chunk[] | select(.sender == \"@glados:aperture.example\" and .content.body == \"This was a triumph\")'",
            timeout=60,
        )

    with subtest("restart and recovery key"):
        machine.succeed("systemctl restart nio-smith.service")
        machine.wait_until_succeeds("test $(journalctl -u nio-smith -o cat | grep -c 'Logged in as @glados:aperture.example$') -ge 2", timeout=60)
        machine.succeed("nio-smith-admin --show-recovery-key")
        machine.succeed("test $(stat -c %a /var/lib/nio-smith) = 700")

    machine.succeed("systemctl stop nio-smith.service")
    machine.succeed("test $(systemctl show nio-smith -p Result --value) = success")
  '';
}
