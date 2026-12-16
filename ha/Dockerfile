FROM nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce AS guest
RUN apk add --no-cache linux-virt keepalived socat iproute2 kmod cpio
COPY init keepalived.conf /
RUN set -eu; chmod 755 /init; mkdir -p /run /dev /proc /sys /tmp; \
    ver=$(ls /lib/modules | head -1); \
    for driver in virtio_pci virtio_net af_packet; do modprobe -S "$ver" --show-depends "$driver" || exit 1; done > /drivers; \
    (echo usr; find bin sbin etc usr/bin usr/sbin usr/lib lib -path '*/modules/*' -prune -o -print; \
     find lib/modules -type d; \
     echo init; echo keepalived.conf; echo drivers; echo dev; echo proc; echo sys; echo tmp; echo run; \
     awk '/^insmod/ {sub("^/","",$2);print $2}' /drivers) | cpio -o -H newc | gzip -1 > /guest.gz
FROM nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce
RUN apk add --no-cache qemu-system-x86_64 python3
COPY --from=guest /boot/vmlinuz-virt /kernel
COPY --from=guest /guest.gz /guest.gz
WORKDIR /lab
COPY *.py ./
USER 65534
ENTRYPOINT ["python3","-u","cluster.py"]
