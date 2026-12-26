{
  lib,
  stdenv,
  buildPackages,
  runCommand,
  makeWrapper,
  wrapGAppsHook4,
  gobject-introspection,
  python3,
  gtk4,
  libadwaita,
  gtk4-layer-shell,
  gdk-pixbuf,
  glib,
  gsettings-desktop-schemas,
  adwaita-icon-theme,
  hicolor-icon-theme,
  librsvg,
  webp-pixbuf-loader,
  wl-clipboard,
  xclip,
  xsel,
  fzf,
}:

let
  python = python3.withPackages (ps: [ ps.pygobject3 ]);

  runtimeTools = [
    fzf
    wl-clipboard
    xclip
    xsel
  ];

  # gdk-pixbuf's setup hook only selects a single loaders.cache, but cover art
  # may be SVG or WebP as well as the formats in the base gdk-pixbuf cache.
  # Generate one cache containing the base, SVG, and WebP loaders.
  gdkPixbufLoaders = runCommand "nd3u-gdk-pixbuf-loaders.cache" { preferLocalBuild = true; } ''
    (
      for package in ${
        lib.escapeShellArgs [
          gdk-pixbuf
          librsvg
          webp-pixbuf-loader
        ]
      }; do
        GDK_PIXBUF_MODULEDIR="$package/${gdk-pixbuf.moduleDir}" \
          ${stdenv.hostPlatform.emulator buildPackages} ${gdk-pixbuf.dev}/bin/gdk-pixbuf-query-loaders
      done
    ) > "$out"
  '';
in
stdenv.mkDerivation (finalAttrs: {
  pname = "nd3u";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./nd3u
      ./nd3u_core.py
      ./tests
      ./README.md
      ./VIBECODED.md
    ];
  };

  strictDeps = true;

  nativeBuildInputs = [
    gobject-introspection
    makeWrapper
    wrapGAppsHook4
  ];

  buildInputs = [
    adwaita-icon-theme
    gdk-pixbuf
    glib
    gsettings-desktop-schemas
    gtk4
    gtk4-layer-shell
    hicolor-icon-theme
    libadwaita
    librsvg
    python
    webp-pixbuf-loader
  ];

  dontConfigure = true;
  dontBuild = true;

  doCheck = true;

  checkPhase = ''
    runHook preCheck
    ${python}/bin/python3 -m unittest discover -s tests -v
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall

    install -Dm755 nd3u "$out/share/nd3u/nd3u"
    install -Dm644 nd3u_core.py "$out/share/nd3u/nd3u_core.py"
    install -Dm644 README.md VIBECODED.md -t "$out/share/doc/nd3u"

    makeWrapper "${python}/bin/python3" "$out/bin/nd3u" \
      --add-flags "$out/share/nd3u/nd3u"

    runHook postInstall
  '';

  # Runs before gappsWrapperArgsHook, so wrapGAppsHook4 picks up the merged cache.
  postInstall = ''
    export GDK_PIXBUF_MODULE_FILE="${gdkPixbufLoaders}"
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      --prefix PATH : "${lib.makeBinPath runtimeTools}"
      --prefix XDG_DATA_DIRS : "${
        lib.makeSearchPath "share" [
          adwaita-icon-theme
          hicolor-icon-theme
          gtk4
        ]
      }"
    )
  '';

  doInstallCheck = true;

  installCheckPhase = ''
    runHook preInstallCheck
    PYTHONDONTWRITEBYTECODE=1 "$out/bin/nd3u" --version | grep -F "${finalAttrs.version}"
    runHook postInstallCheck
  '';

  meta = {
    description = "Rofi-style Navidrome album and playlist picker for Wayland (AI vibecoded slop)";
    homepage = "https://github.com/ProggerX/nd3u";
    mainProgram = "nd3u";
    platforms = lib.platforms.linux;
  };
})
