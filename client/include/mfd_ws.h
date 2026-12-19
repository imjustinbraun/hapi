#ifndef MFD_WS_H
#define MFD_WS_H

#include <stdbool.h>
#include <stddef.h>

typedef struct {
    int fd;
    bool connected;
} mfd_ws_t;

/* Connect to ws://host:port/path (plain TCP RFC 6455 WebSocket, VLAN 2) */
int  mfd_ws_connect(mfd_ws_t *ws, const char *url, int timeout_ms);
void mfd_ws_close(mfd_ws_t *ws);
int  mfd_ws_send_text(mfd_ws_t *ws, const char *text, size_t len);
int  mfd_ws_send_pong(mfd_ws_t *ws, const unsigned char *payload, size_t len);

/* Receive one text frame. Returns:
 *   >0: length of text placed into *out_buf (caller frees *out_buf)
 *    0: timeout (no frame ready within timeout_ms)
 *   -1: closed or error
 */
int  mfd_ws_recv_text(mfd_ws_t *ws, char **out_buf, int timeout_ms);

#endif
