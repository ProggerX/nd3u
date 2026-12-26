{
  pkgs ? import <nixpkgs> { },
}:

let
  python = pkgs.python3.withPackages (ps: [ ps.pygobject3 ]);
in
pkgs.mkShell {
  name = "nd3u";

  packages = [
    python
    pkgs.gtk4
    pkgs.libadwaita
    pkgs.gtk4-layer-shell
    pkgs.gobject-introspection
    pkgs.adwaita-icon-theme
    pkgs.gsettings-desktop-schemas
    pkgs.fzf
    pkgs.wl-clipboard
    pkgs.xclip
    pkgs.librsvg
    pkgs.gdk-pixbuf
    pkgs.webp-pixbuf-loader
  ];

  shellHook = ''
    export ND3U_PYTHON="${python}/bin/python3"

    # Make libadwaita/GTK find the compiled GSettings schemas. Without this,
    # AdwStyleManager logs: GLib-GIO-CRITICAL g_settings_schema_source_lookup:
    # assertion 'source != NULL' failed.
    for _nd3u_schema_dir in "${pkgs.gsettings-desktop-schemas}/share/gsettings-schemas"/*; do
      export XDG_DATA_DIRS="$_nd3u_schema_dir''${XDG_DATA_DIRS:+:$XDG_DATA_DIRS}"
    done

    # gdk-pixbuf's Nix setup hook only keeps one external loaders.cache.
    # Merge the base loaders, the SVG loader (librsvg) and the WebP loader so
    # cover art in WebP format also decodes.
    _nd3u_pixbuf_dir="$(mktemp -d)"
    cat \
      "${pkgs.gdk-pixbuf}/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache" \
      "''${GDK_PIXBUF_MODULE_FILE:-/dev/null}" \
      "${pkgs.webp-pixbuf-loader}/lib/gdk-pixbuf-2.0/2.10.0/webp-loaders.cache" \
      > "$_nd3u_pixbuf_dir/loaders.cache" 2>/dev/null || true
    export GDK_PIXBUF_MODULE_FILE="$_nd3u_pixbuf_dir/loaders.cache"
  '';
}
