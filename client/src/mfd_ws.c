#include "mfd_ws.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

static int write_all(int fd, const unsigned char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = send(fd, buf + off, len - off, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

static int read_exact(int fd, unsigned char *buf, size_t len, int timeout_ms) {
    size_t off = 0;
    while (off < len) {
        struct pollfd pfd = { .fd = fd, .events = POLLIN };
        int pr = poll(&pfd, 1, timeout_ms);
        if (pr == 0) return (off == 0) ? 0 : -1;
        if (pr < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        ssize_t n = recv(fd, buf + off, len - off, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 1;
}

int mfd_ws_connect(mfd_ws_t *ws, const char *url, int timeout_ms) {
    memset(ws, 0, sizeof(*ws));
    ws->fd = -1;
    if (!url || strncmp(url, "ws://", 5) != 0) return -1;

    char host[256] = {0};
    char port[16] = "80";
    char path[256] = "/";
    const char *p = url + 5;
    const char *slash = strchr(p, '/');
    const char *host_end = slash ? slash : p + strlen(p);
    const char *colon = memchr(p, ':', (size_t)(host_end - p));
    if (colon) {
        size_t hl = (size_t)(colon - p);
        size_t pl = (size_t)(host_end - (colon + 1));
        if (hl >= sizeof(host) || pl >= sizeof(port)) return -1;
        memcpy(host, p, hl);
        memcpy(port, colon + 1, pl);
        port[pl] = '\0';
    } else {
        size_t hl = (size_t)(host_end - p);
        if (hl >= sizeof(host)) return -1;
        memcpy(host, p, hl);
    }
    if (slash) {
        strncpy(path, slash, sizeof(path) - 1);
    }

    struct addrinfo hints = {0}, *res = NULL;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(host, port, &hints, &res) != 0) return -1;

    int fd = -1;
    for (struct addrinfo *rp = res; rp; rp = rp->ai_next) {
        fd = socket(rp->ai_family, rp->ai_socktype, rp->ai_protocol);
        if (fd < 0) continue;
        struct timeval tv = { .tv_sec = timeout_ms / 1000, .tv_usec = (timeout_ms % 1000) * 1000 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
        if (connect(fd, rp->ai_addr, rp->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd < 0) return -1;

    /* RFC 6455 opening handshake */
    char req[1024];
    int req_len = snprintf(req, sizeof(req),
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n",
        path, host, port);
    if (req_len <= 0 || write_all(fd, (const unsigned char *)req, (size_t)req_len) < 0) {
        close(fd);
        return -1;
    }

    char resp[2048];
    size_t got = 0;
    while (got + 1 < sizeof(resp)) {
        unsigned char ch;
        int r = read_exact(fd, &ch, 1, timeout_ms);
        if (r <= 0) { close(fd); return -1; }
        resp[got++] = (char)ch;
        resp[got] = '\0';
        if (got >= 4 && memcmp(resp + got - 4, "\r\n\r\n", 4) == 0) break;
    }
    if (!strstr(resp, " 101 ")) {
        close(fd);
        return -1;
    }

    ws->fd = fd;
    ws->connected = true;
    return 0;
}

void mfd_ws_close(mfd_ws_t *ws) {
    if (ws->fd >= 0) {
        close(ws->fd);
        ws->fd = -1;
    }
    ws->connected = false;
}

static int send_frame(mfd_ws_t *ws, uint8_t opcode, const unsigned char *data, size_t len) {
    if (!ws->connected || ws->fd < 0) return -1;
    unsigned char hdr[14];
    size_t hlen = 0;
    hdr[hlen++] = (uint8_t)(0x80u | (opcode & 0x0Fu));
    if (len < 126) {
        hdr[hlen++] = (uint8_t)(0x80u | len);
    } else if (len < 65536) {
        hdr[hlen++] = 0x80u | 126u;
        hdr[hlen++] = (uint8_t)(len >> 8);
        hdr[hlen++] = (uint8_t)(len & 0xFF);
    } else {
        hdr[hlen++] = 0x80u | 127u;
        for (int i = 7; i >= 0; i--) hdr[hlen++] = (uint8_t)((uint64_t)len >> (i * 8));
    }
    uint32_t mask_v = (uint32_t)rand() ^ ((uint32_t)time(NULL) << 16);
    unsigned char mask[4] = {
        (unsigned char)(mask_v & 0xFF),
        (unsigned char)((mask_v >> 8) & 0xFF),
        (unsigned char)((mask_v >> 16) & 0xFF),
        (unsigned char)((mask_v >> 24) & 0xFF)
    };
    memcpy(hdr + hlen, mask, 4);
    hlen += 4;
    if (write_all(ws->fd, hdr, hlen) < 0) return -1;
    if (len > 0) {
        unsigned char *masked = malloc(len);
        if (!masked) return -1;
        for (size_t i = 0; i < len; i++) masked[i] = data[i] ^ mask[i & 3];
        int rc = write_all(ws->fd, masked, len);
        free(masked);
        if (rc < 0) return -1;
    }
    return 0;
}

int mfd_ws_send_text(mfd_ws_t *ws, const char *text, size_t len) {
    return send_frame(ws, 0x1, (const unsigned char *)text, len);
}

int mfd_ws_send_pong(mfd_ws_t *ws, const unsigned char *payload, size_t len) {
    return send_frame(ws, 0xA, payload, len);
}

int mfd_ws_recv_text(mfd_ws_t *ws, char **out_buf, int timeout_ms) {
    *out_buf = NULL;
    if (!ws->connected || ws->fd < 0) return -1;

    for (;;) {
        unsigned char h2[2];
        int r = read_exact(ws->fd, h2, 2, timeout_ms);
        if (r == 0) return 0;
        if (r < 0) { ws->connected = false; return -1; }

        uint8_t opcode = h2[0] & 0x0Fu;
        bool masked = (h2[1] & 0x80u) != 0;
        uint64_t plen = h2[1] & 0x7Fu;
        if (plen == 126) {
            unsigned char ext[2];
            if (read_exact(ws->fd, ext, 2, 5000) <= 0) { ws->connected = false; return -1; }
            plen = ((uint64_t)ext[0] << 8) | ext[1];
        } else if (plen == 127) {
            unsigned char ext[8];
            if (read_exact(ws->fd, ext, 8, 5000) <= 0) { ws->connected = false; return -1; }
            plen = 0;
            for (int i = 0; i < 8; i++) plen = (plen << 8) | ext[i];
        }
        if (plen > 1024 * 1024) { ws->connected = false; return -1; }

        unsigned char mask[4] = {0};
        if (masked && read_exact(ws->fd, mask, 4, 5000) <= 0) {
            ws->connected = false;
            return -1;
        }
        unsigned char *buf = malloc((size_t)plen + 1);
        if (!buf) return -1;
        if (plen > 0 && read_exact(ws->fd, buf, (size_t)plen, 5000) <= 0) {
            free(buf);
            ws->connected = false;
            return -1;
        }
        if (masked) {
            for (size_t i = 0; i < (size_t)plen; i++) buf[i] ^= mask[i & 3];
        }
        buf[plen] = '\0';

        if (opcode == 0x9) { /* WS Ping -> auto Pong */
            mfd_ws_send_pong(ws, buf, (size_t)plen);
            free(buf);
            continue;
        } else if (opcode == 0xA) { /* Pong */
            free(buf);
            continue;
        } else if (opcode == 0x8) { /* Close */
            free(buf);
            ws->connected = false;
            return -1;
        } else if (opcode == 0x1) { /* Text */
            *out_buf = (char *)buf;
            return (int)plen;
        } else {
            free(buf);
            continue;
        }
    }
}
