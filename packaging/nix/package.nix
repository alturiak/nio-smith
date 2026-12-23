# The bot with the requirements of all included plugins, and the Rust module smith_matrix built from source
{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  rustPlatform,
  pkg-config,
  aws-lc,
  sqlite,
  revision ? null,
  # packages other plugins need, e.g. ps: [ ps.tabulate ]
  extraPythonPackages ? (ps: [ ]),
}:

let
  root = ../..;
  version = (lib.importTOML (root + "/pyproject.toml")).tool.poetry.version;

  smithMatrix =
    ps:
    ps.buildPythonPackage {
      pname = "smith_matrix";
      inherit version;
      pyproject = true;
      src = lib.fileset.toSource {
        root = root + "/rust";
        fileset = root + "/rust";
      };
      cargoDeps = rustPlatform.importCargoLock { lockFile = root + "/rust/Cargo.lock"; };
      nativeBuildInputs = [
        rustPlatform.cargoSetupHook
        rustPlatform.maturinBuildHook
        pkg-config
      ];
      # nixpkgs has Rust packages use its own ones instead of those bundled with their crates
      buildInputs = [
        aws-lc
        sqlite
      ];
      pythonImportsCheck = [ "smith_matrix" ];
    };

  # not in nixpkgs, the version and one of the checksums of requirements.lock
  howlongtobeatpy =
    ps:
    ps.buildPythonPackage rec {
      pname = "howlongtobeatpy";
      version = "1.0.25";
      format = "wheel";
      src = ps.fetchPypi {
        inherit pname version format;
        dist = "py3";
        python = "py3";
        sha256 = "d0d9ded1b566c5f2a2f93d84cf23fe2088862c6f692cf87836d719dd960a85a6";
      };
      dependencies = [
        ps.aiohttp
        ps.beautifulsoup4
        ps.requests
      ];
      pythonImportsCheck = [ "howlongtobeatpy" ];
    };

  python = python3.withPackages (
    ps:
    [
      (smithMatrix ps)
      (howlongtobeatpy ps)
      ps.aiohttp
      ps.certifi
      ps.cryptography
      ps.dateparser
      ps.dnspython
      ps.feedparser
      ps.filelock
      ps.humanize
      ps.jsonpickle
      ps.markdown-it-py
      ps.pillow
      ps.pyyaml
      ps.rapidfuzz
      ps.requests
      ps.urlextract
      ps.uvloop
      ps.yarl
    ]
    ++ extraPythonPackages ps
  );
in
stdenvNoCC.mkDerivation {
  pname = "nio-smith";
  inherit version;

  src = lib.fileset.toSource {
    inherit root;
    fileset = lib.fileset.difference (lib.fileset.unions [
      (root + "/LICENSE")
      (root + "/core")
      (root + "/main.py")
      (root + "/plugins")
      (root + "/pyproject.toml")
      (root + "/sample.config.yaml")
      (root + "/smith_api")
    ]) (lib.fileset.fileFilter (file: lib.hasPrefix "test_" file.name) (root + "/plugins"));
  };

  nativeBuildInputs = [ makeWrapper ];

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/nio-smith $out/share/nio-smith
    cp -r . $out/lib/nio-smith
    ${lib.optionalString (revision != null) "echo ${revision} > $out/lib/nio-smith/BUILD"}
    ln -s $out/lib/nio-smith/sample.config.yaml $out/share/nio-smith/
    ln -s $out/lib/nio-smith/plugins $out/share/nio-smith/plugins
    ${python}/bin/python -m compileall -q $out/lib/nio-smith
    makeWrapper ${python}/bin/python $out/bin/nio-smith --add-flags "-s $out/lib/nio-smith/main.py"
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = "$out/bin/nio-smith --help > /dev/null";

  meta = {
    description = "Modular Matrix bot";
    homepage = "https://code.pack.rocks/alturiak/nio-smith";
    license = lib.licenses.asl20;
    mainProgram = "nio-smith";
    platforms = [
      "x86_64-linux"
      "aarch64-linux"
    ];
  };
}
