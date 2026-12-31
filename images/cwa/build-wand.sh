#!/bin/sh
# Use Debian's signed, patched source and build only the ImageMagick stack needed
# by Wand. Do not mix suites or substitute incompatible libxml2 SONAMEs.
set -eu
export DEBIAN_FRONTEND=noninteractive
sed 's/^Types: deb$/Types: deb-src/' /etc/apt/sources.list.d/debian.sources > /etc/apt/sources.list.d/source.sources
apt-get update -o APT::Update::Error-Mode=any
apt-get install -y --no-install-recommends build-essential dpkg-dev pkgconf \
    libjpeg62-turbo-dev libpng-dev libwebp-dev libfreetype-dev libfontconfig-dev \
    libtiff-dev liblcms2-dev zlib1g-dev
mkdir /build
cd /build
apt-get source imagemagick
cd imagemagick-*/
version=$(dpkg-parsechangelog --show-field Version)
dpkg --compare-versions "$version" ge '8:7.1.1.43+dfsg1-1+deb13u16'
export DEB_BUILD_MAINT_OPTIONS=hardening=+all
eval "$(dpkg-buildflags --export=sh)"
./configure --prefix=/usr/local --sysconfdir=/etc --disable-static --disable-hdri \
    --without-xml --without-x --without-perl --without-magick-plus-plus --without-modules \
    --without-gcc-arch --disable-openmp --with-quantum-depth=16
make -j4 --silent
make --silent install-strip DESTDIR=/build/pkg
cd /build/pkg
# Leave distro configuration and CWA policy in /etc/ImageMagick-7.
mkdir -p DEBIAN usr/share/doc/library-magickwand
cp /build/imagemagick-*/debian/copyright usr/share/doc/library-magickwand/
cat > DEBIAN/control <<CONTROL
Package: library-magickwand
Source: imagemagick ($version)
Version: ${version}+library1
Architecture: $(dpkg --print-architecture)
Maintainer: Personal Library <library@example.invalid>
Description: Debian ImageMagick for CWA covers, built without XML
Depends: imagemagick-7-common (= $version), libjpeg62-turbo, libpng16-16t64, libwebp7, libwebpdemux2, libwebpmux3, libfreetype6, libfontconfig1, libtiff6, liblcms2-2, zlib1g
CONTROL
mkdir /build/runtime
mv DEBIAN /build/runtime/
mkdir -p /build/runtime/usr/local/lib /build/runtime/usr/share/doc
mv usr/local/lib/libMagick*.so* /build/runtime/usr/local/lib/
mv usr/share/doc/library-magickwand /build/runtime/usr/share/doc/
dpkg-deb --build --root-owner-group /build/runtime /wand.deb
