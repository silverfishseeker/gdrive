# Throw-away Ubuntu with systemd and a user session, to test gdrive without touching the host.
FROM ubuntu:26.04
ENV DEBIAN_FRONTEND=noninteractive
ARG RCLONE_VERSION=1.76.0
RUN apt-get update && apt-get install -y --no-install-recommends \
      systemd systemd-sysv dbus dbus-user-session libpam-systemd \
      python3 python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 xvfb xauth \
      fuse3 psmisc procps iproute2 iptables sudo curl ca-certificates unzip \
 && rm -rf /var/lib/apt/lists/*
RUN arch="$(dpkg --print-architecture)" \
 && curl -fsSL -o /tmp/rclone.zip "https://downloads.rclone.org/v${RCLONE_VERSION}/rclone-v${RCLONE_VERSION}-linux-${arch}.zip" \
 && unzip -q /tmp/rclone.zip -d /tmp && install -m 755 /tmp/rclone-v*/rclone /usr/local/bin/rclone && rm -rf /tmp/rclone*
RUN (id ubuntu >/dev/null 2>&1 && userdel -r ubuntu || true) \
 && useradd -m -u 1000 -s /bin/bash tester \
 && echo "tester ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/tester \
 && echo user_allow_other >> /etc/fuse.conf
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
