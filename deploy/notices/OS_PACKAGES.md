# OpenSmith v0.1.1 final images — Alpine OS package notice list

Generated: 2026-12-24 (UTC) from the final image APK databases and reconciled with the final CycloneDX SBOMs.

**Engineering notice list; not legal advice; legal review NOT APPROVED.**

Source: `/lib/apk/db/installed` read read-only from each frozen final image; reconciled 1:1 with the Trivy CycloneDX SBOMs (`container-api/web/postgres.cdx.json`, final). `declared_license` is Alpine's `L:` license metadata (the authoritative package declaration); Trivy's normalized license field is not used here for OS rows because it splits/rewrites expressions (e.g. `2-clause BSD-like license` → `2-clause`/`BSD-3-Clause`/`license`).

**Text requirement / status:**

- `TEXT_INCLUDED` — component-specific licence/copyright text obtained (nginx + 5 modules: `/usr/share/licenses/*/COPYRIGHT` extracted from the final web image; `libgd`: upstream `COPYING` fetched).
- `METADATA_ONLY` — package name/version/declared licence/origin/upstream URL and canonical SPDX text(s) for the declared licence family are included, but **no per-package copyright notice or upstream LICENSE file** was obtained; no per-package source offer is made here.
- `UNKNOWN` — no licence field in the installed DB (virtual meta packages); unresolved.

`source URL` = upstream project URL from APK installed DB `U:` (plus Alpine origin and aports commit `c:` in `OS_PACKAGES.csv`; Alpine package page: `https://pkgs.alpinelinux.org/packages?name=<pkg>`). Alpine source code is available from Alpine aports (`https://gitlab.alpinelinux.org/alpine/aports`) at the recorded origin/commit; a written source offer for the images has NOT been produced.


## API image — 38 APK packages (`opensmith-api:0.1.1-public`)

| Package | Version | Declared license | Origin (aports) | Upstream URL | Text status | Text file(s) |
|---|---|---|---|---|---|---|
| `.python-rundeps` | 20261216.025244 | NOASSERTION | `` |  | UNKNOWN | — |
| `alpine-baselayout-data` | 3.8.0-r0 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-baselayout` | 3.8.0-r0 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-keys` | 2.6-r0 | MIT | `alpine-keys` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `alpine-release` | 3.25.1-r0 | MIT | `alpine-base` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `apk-tools` | 3.0.12-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `busybox-binsh` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `busybox` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `ca-certificates-bundle` | 20261020-r0 | MPL-2.0 AND MIT | `ca-certificates` | https://www.mozilla.org/en-US/about/governance/policies/security-group/certs/ | METADATA_ONLY | MPL-2.0.txt, MIT.txt |
| `ca-certificates` | 20261020-r0 | MPL-2.0 AND MIT | `ca-certificates` | https://www.mozilla.org/en-US/about/governance/policies/security-group/certs/ | METADATA_ONLY | MPL-2.0.txt, MIT.txt |
| `gdbm` | 1.26-r0 | GPL-3.0-or-later | `gdbm` | https://www.gnu.org/software/gdbm/ | METADATA_ONLY | GPL-3.0-or-later.txt |
| `keyutils-libs` | 1.6.3-r4 | GPL-2.0-or-later AND LGPL-2.0-or-later | `keyutils` | https://people.redhat.com/~dhowells/keyutils/ | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.0-or-later.txt |
| `krb5-conf` | 1.0-r2 | MIT | `krb5-conf` | https://web.mit.edu/kerberos/www/ | METADATA_ONLY | MIT.txt |
| `krb5-libs` | 1.22.4-r0 | MIT | `krb5` | https://web.mit.edu/kerberos/www/ | METADATA_ONLY | MIT.txt |
| `libapk` | 3.0.12-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `libbz2` | 1.0.8-r6 | bzip2-1.0.6 | `bzip2` | https://sourceware.org/bzip2/ | METADATA_ONLY | bzip2-1.0.6.txt |
| `libcom_err` | 1.47.4-r0 | GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause AND MIT | `e2fsprogs` | https://e2fsprogs.sourceforge.net/ | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.0-or-later.txt, BSD-3-Clause.txt, MIT.txt |
| `libcrypto3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libffi` | 3.8.3-r0 | MIT | `libffi` | https://sourceware.org/libffi/ | METADATA_ONLY | MIT.txt |
| `libintl` | 1.0-r0 | LGPL-2.1-or-later | `gettext` | https://www.gnu.org/software/gettext/gettext.html | METADATA_ONLY | LGPL-2.1-or-later.txt |
| `libncursesw` | 6.6_p20261114-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `libnsl` | 2.0.1-r2 | LGPL-2.0-or-later | `libnsl` | https://github.com/thkukuk/libnsl | METADATA_ONLY | LGPL-2.0-or-later.txt |
| `libpanelw` | 6.6_p20261114-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `libssl3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libtirpc-conf` | 1.3.5-r1 | BSD-3-Clause | `libtirpc` | https://sourceforge.net/projects/libtirpc/ | METADATA_ONLY | BSD-3-Clause.txt |
| `libtirpc` | 1.3.5-r1 | BSD-3-Clause | `libtirpc` | https://sourceforge.net/projects/libtirpc/ | METADATA_ONLY | BSD-3-Clause.txt |
| `libuuid` | 2.42.4-r3 | BSD-3-Clause | `util-linux` | https://git.kernel.org/cgit/utils/util-linux/util-linux.git | METADATA_ONLY | BSD-3-Clause.txt |
| `libverto` | 0.3.2-r2 | MIT | `libverto` | https://github.com/latchset/libverto | METADATA_ONLY | MIT.txt |
| `musl-utils` | 1.2.6-r7 | MIT AND BSD-2-Clause AND GPL-2.0-or-later | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt, BSD-2-Clause.txt, GPL-2.0-or-later.txt |
| `musl` | 1.2.6-r7 | MIT | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt |
| `ncurses-terminfo-base` | 6.6_p20261114-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `readline` | 8.3.3-r1 | GPL-3.0-or-later | `readline` | https://tiswww.cwru.edu/php/chet/readline/rltop.html | METADATA_ONLY | GPL-3.0-or-later.txt |
| `scanelf` | 1.3.11-r0 | GPL-2.0-only | `pax-utils` | https://wiki.gentoo.org/wiki/Hardened/PaX_Utilities | METADATA_ONLY | GPL-2.0-only.txt |
| `sqlite-libs` | 3.54.1-r1 | blessing | `sqlite` | https://www.sqlite.org/ | METADATA_ONLY | blessing.txt |
| `ssl_client` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `tzdata` | 2026f-r0 | Public-Domain | `tzdata` | https://www.iana.org/time-zones | METADATA_ONLY | Public-Domain-NOTE.txt |
| `xz-libs` | 5.8.5-r0 | GPL-2.0-or-later AND 0BSD AND Public-Domain AND LGPL-2.1-or-later | `xz` | https://tukaani.org/xz/ | METADATA_ONLY | GPL-2.0-or-later.txt, 0BSD.txt, Public-Domain-NOTE.txt, LGPL-2.1-or-later.txt |
| `zlib` | 1.4-r0 | Zlib | `zlib` | https://zlib.net/ | METADATA_ONLY | Zlib.txt |

## Web (nginx) image — 71 APK packages (`opensmith-web:0.1.1-public`)

| Package | Version | Declared license | Origin (aports) | Upstream URL | Text status | Text file(s) |
|---|---|---|---|---|---|---|
| `alpine-baselayout-data` | 3.7.2-r1 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-baselayout` | 3.7.2-r1 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-keys` | 2.6-r0 | MIT | `alpine-keys` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `alpine-release` | 3.24.4-r0 | MIT | `alpine-base` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `aom-libs` | 3.14.1-r0 | BSD-2-Clause AND custom | `aom` | https://aomedia.org/ | METADATA_ONLY | BSD-2-Clause.txt |
| `apk-tools` | 3.0.9-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `brotli-libs` | 1.2.1-r0 | MIT | `brotli` | https://github.com/google/brotli | METADATA_ONLY | MIT.txt |
| `busybox-binsh` | 1.37.0-r35 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `busybox` | 1.37.0-r35 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `c-ares` | 1.34.9-r0 | MIT | `c-ares` | https://c-ares.org/ | METADATA_ONLY | MIT.txt |
| `ca-certificates-bundle` | 20261020-r0 | MPL-2.0 AND MIT | `ca-certificates` | https://www.mozilla.org/en-US/about/governance/policies/security-group/certs/ | METADATA_ONLY | MPL-2.0.txt, MIT.txt |
| `ca-certificates` | 20261020-r0 | MPL-2.0 AND MIT | `ca-certificates` | https://www.mozilla.org/en-US/about/governance/policies/security-group/certs/ | METADATA_ONLY | MPL-2.0.txt, MIT.txt |
| `curl` | 8.23.0-r0 | curl | `curl` | https://curl.se/ | METADATA_ONLY | curl.txt |
| `fontconfig` | 2.17.1-r1 | MIT | `fontconfig` | https://www.freedesktop.org/wiki/Software/fontconfig | METADATA_ONLY | MIT.txt |
| `freetype` | 2.14.3-r0 | FTL OR GPL-2.0-or-later | `freetype` | https://www.freetype.org/ | METADATA_ONLY | FTL.txt, GPL-2.0-or-later.txt |
| `geoip` | 1.6.12-r6 | LGPL-2.1-or-later | `geoip` | http://www.maxmind.com/app/ip-location | METADATA_ONLY | LGPL-2.1-or-later.txt |
| `gettext-envsubst` | 1.0-r0 | GPL-3.0-or-later AND LGPL-2.1-or-later AND MIT | `gettext` | https://www.gnu.org/software/gettext/gettext.html | METADATA_ONLY | GPL-3.0-or-later.txt, LGPL-2.1-or-later.txt, MIT.txt |
| `libapk` | 3.0.9-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `libavif` | 1.4.1-r0 | BSD-2-Clause | `libavif` | https://aomediacodec.github.io/av1-avif/ | METADATA_ONLY | BSD-2-Clause.txt |
| `libbsd` | 0.12.2-r0 | BSD-3-Clause | `libbsd` | https://libbsd.freedesktop.org/ | METADATA_ONLY | BSD-3-Clause.txt |
| `libbz2` | 1.0.8-r6 | bzip2-1.0.6 | `bzip2` | https://sourceware.org/bzip2/ | METADATA_ONLY | bzip2-1.0.6.txt |
| `libcrypto3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libcurl` | 8.23.0-r0 | curl | `curl` | https://curl.se/ | METADATA_ONLY | curl.txt |
| `libdav1d` | 1.5.3-r0 | BSD-2-Clause | `dav1d` | https://code.videolan.org/videolan/dav1d | METADATA_ONLY | BSD-2-Clause.txt |
| `libedit` | 20260508.3.1-r1 | BSD-3-Clause | `libedit` | https://www.thrysoee.dk/editline | METADATA_ONLY | BSD-3-Clause.txt |
| `libexpat` | 2.11.0-r0 | MIT | `expat` | https://libexpat.github.io/ | METADATA_ONLY | MIT.txt |
| `libgcc` | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later | `gcc` | https://gcc.gnu.org | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.1-or-later.txt |
| `libgd` | 2.3.3-r10 | GD | `gd` | https://libgd.github.io/ | TEXT_INCLUDED | libgd-COPYING.txt |
| `libice` | 1.1.2-r0 | X11 | `libice` | https://xorg.freedesktop.org/ | METADATA_ONLY | X11.txt |
| `libidn2` | 2.3.8-r0 | GPL-2.0-or-later OR LGPL-3.0-or-later | `libidn2` | https://www.gnu.org/software/libidn#libidn2 | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-3.0-or-later.txt |
| `libintl` | 1.0-r0 | LGPL-2.1-or-later | `gettext` | https://www.gnu.org/software/gettext/gettext.html | METADATA_ONLY | LGPL-2.1-or-later.txt |
| `libjpeg-turbo` | 3.1.3-r0 | BSD-3-Clause AND IJG AND Zlib | `libjpeg-turbo` | https://libjpeg-turbo.org/ | METADATA_ONLY | BSD-3-Clause.txt, IJG.txt, Zlib.txt |
| `libmd` | 1.2.0-r0 | BSD-3-Clause AND BSD-2-Clause AND ISC AND Beerware AND Public Domain | `libmd` | https://www.hadrons.org/software/libmd/ | METADATA_ONLY | BSD-3-Clause.txt, BSD-2-Clause.txt, ISC.txt, Beerware.txt, Public-Domain-NOTE.txt |
| `libncursesw` | 6.6_p20260516-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `libpng` | 1.6.59-r0 | Libpng | `libpng` | http://www.libpng.org | METADATA_ONLY | Libpng.txt |
| `libpsl` | 0.21.5-r3 | MIT | `libpsl` | https://rockdaboot.github.io/libpsl | METADATA_ONLY | MIT.txt |
| `libsharpyuv` | 1.6.0-r0 | BSD-3-Clause | `libwebp` | https://developers.google.com/speed/webp | METADATA_ONLY | BSD-3-Clause.txt |
| `libsm` | 1.2.6-r0 | MIT | `libsm` | https://xorg.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libssl3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libstdc++` | 15.2.0-r5 | GPL-2.0-or-later AND LGPL-2.1-or-later | `gcc` | https://gcc.gnu.org | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.1-or-later.txt |
| `libunistring` | 1.4.2-r0 | GPL-2.0-or-later OR LGPL-3.0-or-later | `libunistring` | https://www.gnu.org/software/libunistring/ | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-3.0-or-later.txt |
| `libuuid` | 2.42.3-r1 | BSD-3-Clause | `util-linux` | https://git.kernel.org/cgit/utils/util-linux/util-linux.git | METADATA_ONLY | BSD-3-Clause.txt |
| `libwebp` | 1.6.0-r0 | BSD-3-Clause | `libwebp` | https://developers.google.com/speed/webp | METADATA_ONLY | BSD-3-Clause.txt |
| `libx11` | 1.8.14-r0 | X11 | `libx11` | https://xorg.freedesktop.org/ | METADATA_ONLY | X11.txt |
| `libxau` | 1.0.12-r0 | MIT | `libxau` | https://xorg.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libxcb` | 1.17.0-r2 | MIT | `libxcb` | https://xcb.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libxdmcp` | 1.1.5-r1 | MIT | `libxdmcp` | https://xorg.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libxext` | 1.3.7-r0 | MIT | `libxext` | https://xorg.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libxml2` | 2.13.9-r5 | MIT | `libxml2` | https://gitlab.gnome.org/GNOME/libxml2 | METADATA_ONLY | MIT.txt |
| `libxpm` | 3.5.20-r0 | X11 | `libxpm` | https://xorg.freedesktop.org/ | METADATA_ONLY | X11.txt |
| `libxslt` | 1.1.43-r4 | X11 | `libxslt` | http://xmlsoft.org/XSLT/ | METADATA_ONLY | X11.txt |
| `libxt` | 1.3.1-r0 | MIT | `libxt` | https://xorg.freedesktop.org/ | METADATA_ONLY | MIT.txt |
| `libyuv` | 0.0.1928-r0 | BSD-3-Clause | `libyuv` | https://chromium.googlesource.com/libyuv/libyuv/ | METADATA_ONLY | BSD-3-Clause.txt |
| `musl-utils` | 1.2.6-r3 | MIT AND BSD-2-Clause AND GPL-2.0-or-later | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt, BSD-2-Clause.txt, GPL-2.0-or-later.txt |
| `musl` | 1.2.6-r3 | MIT | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt |
| `ncurses-terminfo-base` | 6.6_p20260516-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `nghttp2-libs` | 1.70.0-r0 | MIT | `nghttp2` | https://nghttp2.org | METADATA_ONLY | MIT.txt |
| `nginx-module-acme` | 1.30.9.0.4.2-r1 | 2-clause BSD-like license | `nginx-module-acme` | https://nginx.org/ | TEXT_INCLUDED | nginx-module-acme-COPYRIGHT.txt |
| `nginx-module-geoip` | 1.30.9-r1 | 2-clause BSD-like license | `nginx-module-geoip` | https://nginx.org/ | TEXT_INCLUDED | nginx-module-geoip-COPYRIGHT.txt |
| `nginx-module-image-filter` | 1.30.9-r1 | 2-clause BSD-like license | `nginx-module-image-filter` | https://nginx.org/ | TEXT_INCLUDED | nginx-module-image-filter-COPYRIGHT.txt |
| `nginx-module-njs` | 1.30.9.1.0.2-r1 | 2-clause BSD-like license | `nginx-module-njs` | https://nginx.org/ | TEXT_INCLUDED | nginx-module-njs-COPYRIGHT.txt |
| `nginx-module-xslt` | 1.30.9-r1 | 2-clause BSD-like license | `nginx-module-xslt` | https://nginx.org/ | TEXT_INCLUDED | nginx-module-xslt-COPYRIGHT.txt |
| `nginx` | 1.30.9-r1 | 2-clause BSD-like license | `nginx` | https://nginx.org/ | TEXT_INCLUDED | nginx-COPYRIGHT.txt |
| `pcre2` | 10.49-r0 | BSD-3-Clause | `pcre2` | https://pcre.org/ | METADATA_ONLY | BSD-3-Clause.txt |
| `scanelf` | 1.3.9-r1 | GPL-2.0-only | `pax-utils` | https://wiki.gentoo.org/wiki/Hardened/PaX_Utilities | METADATA_ONLY | GPL-2.0-only.txt |
| `ssl_client` | 1.37.0-r35 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `tiff` | 4.7.2-r0 | libtiff | `tiff` | https://gitlab.com/libtiff/libtiff | METADATA_ONLY | libtiff.txt |
| `tzdata` | 2026f-r0 | Public-Domain | `tzdata` | https://www.iana.org/time-zones | METADATA_ONLY | Public-Domain-NOTE.txt |
| `xz-libs` | 5.8.5-r0 | GPL-2.0-or-later AND 0BSD AND Public-Domain AND LGPL-2.1-or-later | `xz` | https://tukaani.org/xz/ | METADATA_ONLY | GPL-2.0-or-later.txt, 0BSD.txt, Public-Domain-NOTE.txt, LGPL-2.1-or-later.txt |
| `zlib` | 1.3.2-r1 | Zlib | `zlib` | https://zlib.net/ | METADATA_ONLY | Zlib.txt |
| `zstd-libs` | 1.6.0-r1 | BSD-3-Clause OR GPL-2.0-or-later | `zstd` | https://facebook.github.io/zstd/ | METADATA_ONLY | BSD-3-Clause.txt, GPL-2.0-or-later.txt |

## PostgreSQL image — 46 APK packages (`opensmith-postgres:0.1.1-public`)

| Package | Version | Declared license | Origin (aports) | Upstream URL | Text status | Text file(s) |
|---|---|---|---|---|---|---|
| `.postgresql-rundeps` | 20261216.022507 | NOASSERTION | `` |  | UNKNOWN | — |
| `alpine-baselayout-data` | 3.8.0-r0 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-baselayout` | 3.8.0-r0 | GPL-2.0-only | `alpine-baselayout` | https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/alpine-baselayout | METADATA_ONLY | GPL-2.0-only.txt |
| `alpine-keys` | 2.6-r0 | MIT | `alpine-keys` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `alpine-release` | 3.25.1-r0 | MIT | `alpine-base` | https://alpinelinux.org | METADATA_ONLY | MIT.txt |
| `apk-tools` | 3.0.12-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `bash` | 5.3.9-r2 | GPL-3.0-or-later | `bash` | https://www.gnu.org/software/bash/bash.html | METADATA_ONLY | GPL-3.0-or-later.txt |
| `busybox-binsh` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `busybox` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `ca-certificates-bundle` | 20261020-r0 | MPL-2.0 AND MIT | `ca-certificates` | https://www.mozilla.org/en-US/about/governance/policies/security-group/certs/ | METADATA_ONLY | MPL-2.0.txt, MIT.txt |
| `gdbm` | 1.26-r0 | GPL-3.0-or-later | `gdbm` | https://www.gnu.org/software/gdbm/ | METADATA_ONLY | GPL-3.0-or-later.txt |
| `icu-data-full` | 78.3-r0 | ICU | `icu` | https://icu.unicode.org/ | METADATA_ONLY | ICU.txt |
| `icu-libs` | 78.3-r0 | ICU | `icu` | https://icu.unicode.org/ | METADATA_ONLY | ICU.txt |
| `keyutils-libs` | 1.6.3-r4 | GPL-2.0-or-later AND LGPL-2.0-or-later | `keyutils` | https://people.redhat.com/~dhowells/keyutils/ | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.0-or-later.txt |
| `krb5-conf` | 1.0-r2 | MIT | `krb5-conf` | https://web.mit.edu/kerberos/www/ | METADATA_ONLY | MIT.txt |
| `krb5-libs` | 1.22.4-r0 | MIT | `krb5` | https://web.mit.edu/kerberos/www/ | METADATA_ONLY | MIT.txt |
| `libapk` | 3.0.12-r0 | GPL-2.0-only | `apk-tools` | https://gitlab.alpinelinux.org/alpine/apk-tools | METADATA_ONLY | GPL-2.0-only.txt |
| `libcom_err` | 1.47.4-r0 | GPL-2.0-or-later AND LGPL-2.0-or-later AND BSD-3-Clause AND MIT | `e2fsprogs` | https://e2fsprogs.sourceforge.net/ | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.0-or-later.txt, BSD-3-Clause.txt, MIT.txt |
| `libcrypto3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libedit` | 20260512.3.1-r0 | BSD-3-Clause | `libedit` | https://www.thrysoee.dk/editline | METADATA_ONLY | BSD-3-Clause.txt |
| `libffi` | 3.8.3-r0 | MIT | `libffi` | https://sourceware.org/libffi/ | METADATA_ONLY | MIT.txt |
| `libgcc` | 15.2.0-r9 | GPL-2.0-or-later AND LGPL-2.1-or-later | `gcc` | https://gcc.gnu.org | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.1-or-later.txt |
| `libldap` | 2.6.15-r0 | OLDAP-2.8 | `openldap` | https://www.openldap.org/ | METADATA_ONLY | OLDAP-2.8.txt |
| `libncursesw` | 6.6_p20261114-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `libsasl` | 2.1.28-r9 | BSD-3-Clause-Attribution AND BSD-4-Clause | `cyrus-sasl` | https://www.cyrusimap.org/sasl/ | METADATA_ONLY | BSD-3-Clause-Attribution.txt, BSD-4-Clause.txt |
| `libssl3` | 3.5.10-r0 | Apache-2.0 | `openssl` | https://www.openssl.org/ | METADATA_ONLY | Apache-2.0.txt |
| `libstdc++` | 15.2.0-r9 | GPL-2.0-or-later AND LGPL-2.1-or-later | `gcc` | https://gcc.gnu.org | METADATA_ONLY | GPL-2.0-or-later.txt, LGPL-2.1-or-later.txt |
| `libuuid` | 2.42.4-r3 | BSD-3-Clause | `util-linux` | https://git.kernel.org/cgit/utils/util-linux/util-linux.git | METADATA_ONLY | BSD-3-Clause.txt |
| `libverto` | 0.3.2-r2 | MIT | `libverto` | https://github.com/latchset/libverto | METADATA_ONLY | MIT.txt |
| `libxml2` | 2.13.9-r5 | MIT | `libxml2` | https://gitlab.gnome.org/GNOME/libxml2 | METADATA_ONLY | MIT.txt |
| `libxslt` | 1.1.43-r4 | X11 | `libxslt` | http://xmlsoft.org/XSLT/ | METADATA_ONLY | X11.txt |
| `llvm22-libs` | 22.1.8-r1 | Apache-2.0 | `llvm22` | https://llvm.org/ | METADATA_ONLY | Apache-2.0.txt |
| `lz4-libs` | 1.10.0-r1 | BSD-2-Clause AND GPL-2.0-or-later | `lz4` | https://github.com/lz4/lz4 | METADATA_ONLY | BSD-2-Clause.txt, GPL-2.0-or-later.txt |
| `musl-utils` | 1.2.6-r7 | MIT AND BSD-2-Clause AND GPL-2.0-or-later | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt, BSD-2-Clause.txt, GPL-2.0-or-later.txt |
| `musl` | 1.2.6-r7 | MIT | `musl` | https://musl.libc.org/ | METADATA_ONLY | MIT.txt |
| `ncurses-terminfo-base` | 6.6_p20261114-r0 | X11 | `ncurses` | https://invisible-island.net/ncurses/ | METADATA_ONLY | X11.txt |
| `nss_wrapper` | 1.1.12-r1 | BSD-3-Clause | `nss_wrapper` | https://cwrap.org/nss_wrapper.html | METADATA_ONLY | BSD-3-Clause.txt |
| `readline` | 8.3.3-r1 | GPL-3.0-or-later | `readline` | https://tiswww.cwru.edu/php/chet/readline/rltop.html | METADATA_ONLY | GPL-3.0-or-later.txt |
| `scanelf` | 1.3.11-r0 | GPL-2.0-only | `pax-utils` | https://wiki.gentoo.org/wiki/Hardened/PaX_Utilities | METADATA_ONLY | GPL-2.0-only.txt |
| `sqlite-libs` | 3.54.1-r1 | blessing | `sqlite` | https://www.sqlite.org/ | METADATA_ONLY | blessing.txt |
| `ssl_client` | 1.38.0-r13 | GPL-2.0-only | `busybox` | https://busybox.net/ | METADATA_ONLY | GPL-2.0-only.txt |
| `tzdata` | 2026f-r0 | Public-Domain | `tzdata` | https://www.iana.org/time-zones | METADATA_ONLY | Public-Domain-NOTE.txt |
| `xz-libs` | 5.8.5-r0 | GPL-2.0-or-later AND 0BSD AND Public-Domain AND LGPL-2.1-or-later | `xz` | https://tukaani.org/xz/ | METADATA_ONLY | GPL-2.0-or-later.txt, 0BSD.txt, Public-Domain-NOTE.txt, LGPL-2.1-or-later.txt |
| `zlib` | 1.4-r0 | Zlib | `zlib` | https://zlib.net/ | METADATA_ONLY | Zlib.txt |
| `zstd-libs` | 1.6.0-r1 | BSD-3-Clause OR GPL-2.0-or-later | `zstd` | https://facebook.github.io/zstd/ | METADATA_ONLY | BSD-3-Clause.txt, GPL-2.0-or-later.txt |
| `zstd` | 1.6.0-r1 | BSD-3-Clause OR GPL-2.0-or-later | `zstd` | https://facebook.github.io/zstd/ | METADATA_ONLY | BSD-3-Clause.txt, GPL-2.0-or-later.txt |
