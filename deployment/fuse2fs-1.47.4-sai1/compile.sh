#!/bin/sh
# Run inside the pinned Ubuntu buildd root filesystem.
set -eu
umask 022
mkdir src obj tmp fuse
export TMPDIR=/build/tmp
tar -xzf /e2fsprogs.tar.gz --strip-components=1 -C src
patch --directory=src --strip=1 --fuzz=0 < /fuse2fs-readonly.patch
printf '%s  %s\n' "$1" src/misc/fuse2fs.c | sha256sum --check
for package in /libfuse3-*.deb; do dpkg-deb -x "$package" fuse; done
export fuse3_CFLAGS=-I/build/fuse/usr/include/fuse3
export LD_LIBRARY_PATH=/build/fuse/lib/x86_64-linux-gnu
export fuse3_LIBS="$LD_LIBRARY_PATH/libfuse3.so.3"
cd obj
../src/configure --prefix=/opt/sai/fuse2fs-45651efd --disable-nls --disable-fsck \
    --disable-e2initrd-helper --disable-uuidd --enable-fuse2fs
make -j4 libs
make -j4 -C misc fuse2fs
install -D -m 0555 misc/fuse2fs /build/payload/bin/fuse2fs
/build/payload/bin/fuse2fs --version
ldd /build/payload/bin/fuse2fs
cd /build
find payload -type d -exec chmod 0755 {} +
tar --format=gnu --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf candidate.tar payload
gzip -n candidate.tar
