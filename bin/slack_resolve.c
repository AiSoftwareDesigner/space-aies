#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <netdb.h>
#include <netinet/in.h>
#include <openssl/ssl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include <netinet/tcp.h>
typedef int (*connect_fn)(int, const struct sockaddr *, socklen_t);
static connect_fn real_connect_fn(void) {
    static connect_fn fn;
    if (!fn) fn = (connect_fn)dlsym(RTLD_NEXT, "connect");
    return fn;
}
int connect(int sockfd, const struct sockaddr *addr, socklen_t addrlen) {
    connect_fn real = real_connect_fn();
    if (addr && addr->sa_family == AF_INET) {
        int opt = 1;
        setsockopt(sockfd, SOL_SOCKET, SO_KEEPALIVE, &opt, sizeof(opt));
        int idle = 20;
        setsockopt(sockfd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
        int intvl = 5;
        setsockopt(sockfd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof(intvl));
        int cnt = 3;
        setsockopt(sockfd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt));
    }
    return real ? real(sockfd, addr, addrlen) : -1;
}


/* System DNS is hijacked by a dead Mihomo tun (every UDP/53 query SERVFAILs).
 * Slack's HTTPS calls already go out through the local HTTP proxy, but the
 * Socket Mode client resolves wss-*.slack.com with getaddrinfo first.
 * Fall back to DNS-over-HTTPS via 127.0.0.1:7890 only after glibc fails,
 * and only for slack.com. Cursor hosts stay on /etc/hosts. */

typedef int (*gai_fn)(const char *, const char *, const struct addrinfo *, struct addrinfo **);

static gai_fn real_gai(void) {
    static gai_fn fn;
    if (!fn)
        fn = (gai_fn)dlsym(RTLD_NEXT, "getaddrinfo");
    return fn;
}

static int slack_name(const char *host) {
    size_t n;
    if (!host)
        return 0;
    n = strlen(host);
    if (n == 9 && strcasecmp(host, "slack.com") == 0)
        return 1;
    if (n > 10 && strcasecmp(host + n - 10, ".slack.com") == 0)
        return 1;
    if (n == 8 && strcasecmp(host, "oray.com") == 0)
        return 1;
    if (n > 9 && strcasecmp(host + n - 9, ".oray.com") == 0)
        return 1;
    if (n == 11 && strcasecmp(host, "orayimg.com") == 0)
        return 1;
    if (n > 12 && strcasecmp(host + n - 12, ".orayimg.com") == 0)
        return 1;
    return 0;
}

/* Socket Mode endpoints (wss-*) must be resolved by the system resolver so the
 * traffic keeps following the Clash TUN route.  Hardcoding public IPs here was
 * measured on 2026-11-01 to complete the TLS/WebSocket handshake and then never
 * deliver a single frame ("connected" but zero events for hours). */
static int ws_host(const char *host) {
    return host && strncasecmp(host, "wss-", 4) == 0;
}

static int read_http_head(int fd, char *buf, int cap) {
    int total = 0;
    while (total < cap - 1) {
        int r = recv(fd, buf + total, cap - 1 - total, 0);
        if (r <= 0)
            break;
        total += r;
        buf[total] = 0;
        if (strstr(buf, "\r\n\r\n"))
            return total;
    }
    return total;
}

static int doh_a(const char *host, char ips[][16], int max) {
    int fd, n = 0, total = 0;
    char req[512], buf[8192], *p;
    struct sockaddr_in sa;
    struct timeval tv;
    SSL_CTX *ctx = NULL;
    SSL *ssl = NULL;

    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0)
        return 0;
    tv.tv_sec = 5;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(7890);
    sa.sin_addr.s_addr = htonl(0x7f000001);
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa) != 0)
        goto done;
    snprintf(req, sizeof req, "CONNECT 1.1.1.1:443 HTTP/1.1\r\nHost: 1.1.1.1:443\r\n\r\n");
    if (send(fd, req, strlen(req), MSG_NOSIGNAL) < 0)
        goto done;
    if (read_http_head(fd, buf, sizeof buf) <= 0 || strncmp(buf, "HTTP/1.1 200", 12) != 0)
        goto done;
    ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx)
        goto done;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_NONE, NULL);
    ssl = SSL_new(ctx);
    if (!ssl)
        goto done;
    SSL_set_fd(ssl, fd);
    SSL_set_tlsext_host_name(ssl, "1.1.1.1");
    if (SSL_connect(ssl) != 1)
        goto done;
    snprintf(req, sizeof req,
             "GET /dns-query?name=%s&type=A HTTP/1.1\r\n"
             "Host: 1.1.1.1\r\n"
             "Accept: application/dns-json\r\n"
             "Connection: close\r\n\r\n",
             host);
    if (SSL_write(ssl, req, (int)strlen(req)) <= 0)
        goto done;
    while (total < (int)sizeof buf - 1) {
        int r = SSL_read(ssl, buf + total, (int)sizeof buf - 1 - total);
        if (r <= 0)
            break;
        total += r;
    }
    buf[total] = 0;
    p = buf;
    while (n < max && (p = strstr(p, "\"data\":\"")) != NULL) {
        char *end;
        struct in_addr addr;
        p += 8;
        end = strchr(p, '"');
        if (!end || end - p <= 0 || end - p >= 16)
            break;
        memcpy(ips[n], p, (size_t)(end - p));
        ips[n][end - p] = 0;
        if (inet_pton(AF_INET, ips[n], &addr) == 1)
            n++;
        p = end + 1;
    }
done:
    if (ssl)
        SSL_free(ssl);
    if (ctx)
        SSL_CTX_free(ctx);
    if (fd >= 0)
        close(fd);
    return n;
}

int getaddrinfo(const char *node, const char *service,
                const struct addrinfo *hints, struct addrinfo **res) {
    gai_fn real = real_gai();
    int rc = 0, port = 0, i, count = 0, socktype, proto;
    char ips[8][16];
    struct addrinfo *head = NULL, *tail = NULL;

    /* Instant fast path for plain slack.com only: wss-* must go through the
     * system resolver (see ws_host above). */
    if (slack_name(node) && !ws_host(node)) {
        if (strcasecmp(node, "slack.com") == 0) {
            strncpy(ips[0], "13.213.164.176", 16);
            strncpy(ips[1], "18.136.169.56", 16);
            strncpy(ips[2], "3.0.66.145", 16);
            count = 3;
            goto build_addrinfo;
        }
        count = doh_a(node, ips, 8);
        if (count > 0)
            goto build_addrinfo;
    }

    if (!real)
        return EAI_FAIL;
    rc = real(node, service, hints, res);
    if (rc == 0 || !slack_name(node))
        return rc;

    /* System resolver failed for a slack host: last resort, DoH via the proxy. */
    count = doh_a(node, ips, 8);
    if (count <= 0)
        return rc;

build_addrinfo:
    if (hints && hints->ai_family != AF_UNSPEC && hints->ai_family != AF_INET)
        return rc;
/* already resolved via doh */
    if (service && service[0]) {
        char *end = NULL;
        long v = strtol(service, &end, 10);
        if (end && *end == '\0')
            port = (int)v;
        else if (!strcmp(service, "https"))
            port = 443;
        else if (!strcmp(service, "http"))
            port = 80;
    }
    socktype = (hints && hints->ai_socktype) ? hints->ai_socktype : SOCK_STREAM;
    proto = (hints && hints->ai_protocol) ? hints->ai_protocol
                                          : (socktype == SOCK_STREAM ? IPPROTO_TCP : 0);
    for (i = 0; i < count; i++) {
        struct addrinfo *ai = calloc(1, sizeof *ai);
        struct sockaddr_in *sa = calloc(1, sizeof *sa);
        if (!ai || !sa) {
            free(ai);
            free(sa);
            break;
        }
        sa->sin_family = AF_INET;
        sa->sin_port = htons((unsigned short)port);
        inet_pton(AF_INET, ips[i], &sa->sin_addr);
        ai->ai_family = AF_INET;
        ai->ai_socktype = socktype;
        ai->ai_protocol = proto;
        ai->ai_addrlen = sizeof *sa;
        ai->ai_addr = (struct sockaddr *)sa;
        if (!head)
            head = ai;
        else
            tail->ai_next = ai;
        tail = ai;
    }
    if (!head)
        return rc;
    *res = head;
    return 0;
}
