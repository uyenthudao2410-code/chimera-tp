/*
 * CHIMERA-MICRONUCLEUS (Linux POSIX C11 Native Spine)
 * Zero external dependencies — compiles with `gcc -O2 -pthread -Wall -Wextra -o chimera_spine chimera_spine.c`.
 * Targets ~1.5-4 MiB VmRSS on svhome (vs ~58-60 MiB Python daemon = -93% RAM!) while keeping
 * Python Organ workers ephemeral (0.00 MiB when sleeping, woken on demand for complex routes).
 */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#ifdef CHIMERA_PHANTOM_IDLE
#include <limits.h>
#include "phantom_idle.h"
#endif
#include <pthread.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MAX_GHOST_SLOTS 64
#define MAX_GHOST_FILE  (256 * 1024)

typedef struct {
    char path[512];
    long mtime_sec;
    long mtime_nsec;
    size_t size;
    char *data;
    int used;
} GhostSlot;

static int g_port = 9795;
static int g_organ_port = 0;
static int g_idle_secs = 60;
static char g_nixl_path[512] = "/dev/shm/chimera_nixl_ring.bin";
static char **g_organ_argv = NULL;
static volatile sig_atomic_t g_shutdown = 0;
static volatile sig_atomic_t g_stop_fd = -1;
static time_t g_started_at = 0;

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_clients_done = PTHREAD_COND_INITIALIZER;
static unsigned int g_client_threads = 0;
static pid_t g_organ_pid = -1;
static time_t g_organ_last_used = 0;
static uint64_t g_organ_wakes = 0;
static uint64_t g_organ_sleeps = 0;
static double g_last_wake_ms = 0.0;
static uint64_t g_req_native = 0;
static uint64_t g_req_proxied = 0;
static unsigned int g_active_requests = 0;

static GhostSlot g_ghost[MAX_GHOST_SLOTS];
static uint64_t g_ghost_hits = 0;
static uint64_t g_ghost_misses = 0;
static uint64_t g_ghost_saved = 0;
static int g_ghost_cursor = 0;

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
}

static void read_proc_rss_mib(double *rss_mib, double *hwm_mib) {
    *rss_mib = 0.0;
    *hwm_mib = 0.0;
    FILE *f = fopen("/proc/self/status", "r");
    if (!f) return;
    char line[256];
    while (fgets(line, sizeof(line), f)) {
        long kb = 0;
        if (strncmp(line, "VmRSS:", 6) == 0 && sscanf(line + 6, "%ld", &kb) == 1) {
            *rss_mib = (double)kb / 1024.0;
        } else if (strncmp(line, "VmHWM:", 6) == 0 && sscanf(line + 6, "%ld", &kb) == 1) {
            *hwm_mib = (double)kb / 1024.0;
        }
    }
    fclose(f);
}

static void read_host_telemetry(double *load1, double *mem_avail_gb) {
    *load1 = 0.0;
    *mem_avail_gb = 0.0;
    FILE *fl = fopen("/proc/loadavg", "r");
    if (fl) {
        if (fscanf(fl, "%lf", load1) != 1) *load1 = 0.0;
        fclose(fl);
    }
    FILE *fm = fopen("/proc/meminfo", "r");
    if (fm) {
        char line[256];
        while (fgets(line, sizeof(line), fm)) {
            long kb = 0;
            if (strncmp(line, "MemAvailable:", 13) == 0 && sscanf(line + 13, "%ld", &kb) == 1) {
                *mem_avail_gb = (double)kb / 1048576.0;
                break;
            }
        }
        fclose(fm);
    }
}

static int organ_is_awake_locked(void) {
    if (g_organ_pid <= 0) return 0;
    int st = 0;
    pid_t r = waitpid(g_organ_pid, &st, WNOHANG);
    if (r == g_organ_pid || (r < 0 && errno == ECHILD)) {
        g_organ_pid = -1;
        return 0;
    }
    return 1;
}

static int organ_sleep_locked(void) {
    if (g_organ_pid <= 0 || g_active_requests) return 0;
    kill(g_organ_pid, SIGTERM);
    for (int i = 0; i < 20; i++) {
        int st = 0;
        if (waitpid(g_organ_pid, &st, WNOHANG) == g_organ_pid) {
            g_organ_pid = -1;
            g_organ_sleeps++;
            return 1;
        }
        usleep(25000);
    }
    kill(g_organ_pid, SIGKILL);
    waitpid(g_organ_pid, NULL, 0);
    g_organ_pid = -1;
    g_organ_sleeps++;
    return 1;
}

static int connect_local(int port, int timeout_ms) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    inet_pton(AF_INET, "127.0.0.1", &sa.sin_addr);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int organ_ensure_awake_locked(void) {
    g_organ_last_used = time(NULL);
    if (organ_is_awake_locked()) return 1;
    if (!g_organ_argv || !g_organ_argv[0] || g_organ_port <= 0) return 0;
    double t0 = now_ms();
    pid_t pid = fork();
    if (pid < 0) return 0;
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            if (devnull > 2) close(devnull);
        }
        execvp(g_organ_argv[0], g_organ_argv);
        _exit(127);
    }
    g_organ_pid = pid;
    for (int i = 0; i < 160; i++) {
        int s = connect_local(g_organ_port, 120);
        if (s >= 0) {
            close(s);
            g_organ_wakes++;
            g_last_wake_ms = now_ms() - t0;
            g_organ_last_used = time(NULL);
            return 1;
        }
        usleep(40000);
    }
    organ_sleep_locked();
    return 0;
}

/* The event stays readable until all ingress threads observe maintenance.
   Only a nonblocking write is needed in the signal handler. */
static void begin_shutdown(void) {
    int saved_errno = errno;
    uint64_t one = 1;
    g_shutdown = 1;
    if (g_stop_fd >= 0) {
        ssize_t written;
        do {
            written = write(g_stop_fd, &one, sizeof(one));
        } while (written < 0 && errno == EINTR);
    }
    errno = saved_errno;
}

static void *reaper_thread(void *arg) {
    (void)arg;
    struct pollfd stop = {g_stop_fd, POLLIN, 0};
    while (!g_shutdown) {
        int rc = poll(&stop, 1, 500);
        if (rc < 0 && errno == EINTR) continue;
        if (rc != 0 || g_shutdown) break;
        pthread_mutex_lock(&g_mu);
        if (organ_is_awake_locked() && (time(NULL) - g_organ_last_used) >= g_idle_secs) {
            organ_sleep_locked();
        }
        pthread_mutex_unlock(&g_mu);
    }
    return NULL;
}

static int write_all(int fd, const void *data, size_t size) {
    const char *cursor = data;
    while (size > 0) {
        ssize_t n = write(fd, cursor, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        cursor += (size_t)n;
        size -= (size_t)n;
    }
    return 1;
}

static void send_http(int fd, int status, const char *reason, const char *body) {
    size_t blen = strlen(body);
    char hdr[512];
    int hlen = snprintf(
        hdr, sizeof(hdr),
        "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %zu\r\n"
        "Connection: close\r\nX-Chimera-Engine: micronucleus-c11\r\n\r\n",
        status, reason, blen
    );
    if (hlen > 0 && write_all(fd, hdr, (size_t)hlen) && blen > 0) {
        (void)write_all(fd, body, blen);
    }
}

static void finish_request(int forwarded) {
    pthread_mutex_lock(&g_mu);
    g_active_requests--;
    if (forwarded) g_req_proxied++;
    g_organ_last_used = time(NULL);
    pthread_mutex_unlock(&g_mu);
}

static int open_organ(void) {
    if (g_organ_port <= 0 || g_organ_port > 65535 || g_organ_port == g_port) return -1;
    pthread_mutex_lock(&g_mu);
    int ready = !g_organ_argv || organ_ensure_awake_locked();
    if (ready) g_active_requests++;
    pthread_mutex_unlock(&g_mu);
    if (!ready) return -1;

    int fd = connect_local(g_organ_port, 4000);
    if (fd < 0) finish_request(0);
    return fd;
}

static void serve_public_beacon(int client) {
    /* The public discovery document belongs to the active services. A runtime.json
       file can contain private fields and must never be used as its wire format. */
    if (g_organ_port <= 0 || g_organ_port > 65535 || g_organ_port == g_port) {
        send_http(client, 503, "Service Unavailable",
                  "{\"ok\":false,\"error\":\"capability_source_unconfigured\"}");
        return;
    }
    int up = open_organ();
    if (up < 0) {
        send_http(client, 503, "Service Unavailable",
                  "{\"ok\":false,\"error\":\"capability_source_unavailable\"}");
        return;
    }

    /* Send only the fixed public request to loopback, with no caller headers. */
    static const char request[] =
        "GET /.well-known/chimera.json HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
    int received = 0;
    if (write_all(up, request, sizeof(request) - 1)) {
        char block[8192];
        for (;;) {
            ssize_t n = read(up, block, sizeof(block));
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            received = 1;
            if (!write_all(client, block, (size_t)n)) break;
        }
    }
    close(up);
    finish_request(received);
    if (!received) {
        send_http(client, 502, "Bad Gateway",
                  "{\"ok\":false,\"error\":\"capability_source_empty\"}");
    }
}

static void url_decode_into(const char *src, char *dst, size_t max_len) {
    size_t j = 0;
    for (size_t i = 0; src[i] && src[i] != '&' && src[i] != ' ' && j + 1 < max_len; i++) {
        if (src[i] == '%' && src[i + 1] && src[i + 2]) {
            char hex[3] = { src[i + 1], src[i + 2], 0 };
            dst[j++] = (char)strtol(hex, NULL, 16);
            i += 2;
        } else if (src[i] == '+') {
            dst[j++] = ' ';
        } else {
            dst[j++] = src[i];
        }
    }
    dst[j] = '\0';
}

static void handle_nixl_hormones(int fd) {
    uint8_t buf[64];
    FILE *f = fopen(g_nixl_path, "rb");
    if (!f || fread(buf, 1, 64, f) < 64) {
        if (f) fclose(f);
        send_http(fd, 200, "OK", "{\"ok\":false,\"error\":\"nixl_ring_unavailable\"}");
        return;
    }
    fclose(f);
    char magic[5] = { (char)buf[32], (char)buf[33], (char)buf[34], (char)buf[35], 0 };
    uint16_t seq = (uint16_t)buf[36] | ((uint16_t)buf[37] << 8);
    uint16_t crc = (uint16_t)buf[38] | ((uint16_t)buf[39] << 8);
    float v[6];
    memcpy(v, buf + 40, sizeof(v));
    char out[512];
    snprintf(
        out, sizeof(out),
        "{\"ok\":true,\"source\":\"native_c11_64b_ring\",\"magic\":\"%s\",\"seq\":%u,\"crc16\":%u,"
        "\"hormones\":{\"adrenaline\":%.4f,\"cortisol\":%.4f,\"dopamine\":%.4f,"
        "\"melatonin\":%.4f,\"cytokine\":%.4f,\"oxytocin\":%.4f}}",
        magic, seq, crc, v[0], v[1], v[2], v[3], v[4], v[5]
    );
    send_http(fd, 200, "OK", out);
}

static void handle_ghost_get(int fd, const char *query) {
    const char *p = strstr(query, "path=");
    if (!p) {
        send_http(fd, 400, "Bad Request", "{\"ok\":false,\"error\":\"path_required\"}");
        return;
    }
    char path[512];
    url_decode_into(p + 5, path, sizeof(path));
    struct stat st;
    if (stat(path, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size > MAX_GHOST_FILE) {
        send_http(fd, 404, "Not Found", "{\"ok\":false,\"error\":\"file_not_found\"}");
        return;
    }
    int hit = 0;
    size_t sz = (size_t)st.st_size;
    pthread_mutex_lock(&g_mu);
    for (int i = 0; i < MAX_GHOST_SLOTS; i++) {
        if (g_ghost[i].used && strcmp(g_ghost[i].path, path) == 0 &&
            g_ghost[i].mtime_sec == st.st_mtim.tv_sec &&
            g_ghost[i].mtime_nsec == st.st_mtim.tv_nsec &&
            g_ghost[i].size == sz) {
            hit = 1;
            g_ghost_hits++;
            g_ghost_saved += sz;
            break;
        }
    }
    if (!hit) {
        g_ghost_misses++;
        FILE *f = fopen(path, "rb");
        if (f) {
            char *mem = (char *)malloc(sz + 1);
            if (mem) {
                size_t rd = fread(mem, 1, sz, f);
                mem[rd] = '\0';
                GhostSlot *slot = &g_ghost[g_ghost_cursor % MAX_GHOST_SLOTS];
                g_ghost_cursor++;
                free(slot->data);
                snprintf(slot->path, sizeof(slot->path), "%s", path);
                slot->path[sizeof(slot->path) - 1] = '\0';
                slot->mtime_sec = st.st_mtim.tv_sec;
                slot->mtime_nsec = st.st_mtim.tv_nsec;
                slot->size = rd;
                slot->data = mem;
                slot->used = 1;
            }
            fclose(f);
        }
    }
    pthread_mutex_unlock(&g_mu);
    char out[256];
    snprintf(out, sizeof(out), "{\"ok\":true,\"hit\":%s,\"bytes\":%zu}", hit ? "true" : "false", sz);
    send_http(fd, 200, "OK", out);
}

typedef struct {
    unsigned char data[32768];
    size_t sent;
    size_t length;
    int eof;
} RelayDirection;

static int headers_finished(uint32_t *tail, const void *bytes, size_t count) {
    const unsigned char *p = bytes;
    for (size_t i = 0; i < count; ++i) {
        *tail = (*tail << 8) | p[i];
        if (*tail == 0x0d0a0d0a || (*tail & 0xffff) == 0x0a0a) return 1;
    }
    return 0;
}

/* Read and flush each direction independently. A peer FIN only closes the
   corresponding write half after its pending bytes reach the other socket. */
static int relay_request(int client, int upstream, const char *initial, size_t length) {
    RelayDirection flow[2] = {0};
    const int sockets[2] = {client, upstream};
    if (length > sizeof(flow[0].data)) return 0;
    memcpy(flow[0].data, initial, length);
    flow[0].length = length;
    int response_sent = 0;
    uint32_t header_tail = 0;
    int admitted = headers_finished(&header_tail, initial, length);
    while (!flow[0].eof || !flow[1].eof) {
        struct pollfd peers[3];
        for (int i = 0; i < 2; ++i) {
            short events = 0;
            if (!flow[i].eof && !flow[i].length) events |= POLLIN;
            if (flow[1 - i].length) events |= POLLOUT;
            peers[i] = (struct pollfd){events ? sockets[i] : -1, events, 0};
        }
        /* Partial headers never hold maintenance open. Admitted traffic drains
           through its existing connection and keeps the backend awake. */
        peers[2] = (struct pollfd){admitted ? -1 : g_stop_fd, POLLIN, 0};
        int ready = poll(peers, 3, 300000);
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0 || peers[2].revents) return 0;
        for (int i = 0; i < 2; ++i) {
            short events = peers[i].revents;
            if (events & (POLLERR | POLLNVAL)) return 0;
            RelayDirection *out = &flow[1 - i];
            if (out->length && (events & (POLLOUT | POLLHUP))) {
                ssize_t n = send(sockets[i], out->data + out->sent,
                                 out->length - out->sent, MSG_DONTWAIT | MSG_NOSIGNAL);
                if (n > 0) {
                    if (i == 0) response_sent = 1;
                    out->sent += (size_t)n;
                    if (out->sent == out->length) out->length = out->sent = 0;
                } else if (!n || (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK)) {
                    return 0;
                }
            }
            RelayDirection *in = &flow[i];
            if (!in->eof && !in->length && (events & (POLLIN | POLLHUP))) {
                ssize_t n = recv(sockets[i], in->data, sizeof(in->data), MSG_DONTWAIT);
                if (n > 0) {
                    in->length = (size_t)n;
                    if (!admitted) {
                        admitted = i == 1 || headers_finished(&header_tail, in->data, in->length);
                    }
                } else if (!n) {
                    in->eof = 1;
                    (void)shutdown(sockets[1 - i], SHUT_WR);
                } else if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) {
                    return 0;
                }
            }
        }
    }
    return response_sent;
}

static void *serve_client(void *arg) {
    int fd = *(int *)arg;
    free(arg);
    struct timeval tv = { 4, 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    char buf[32768];
    size_t used = 0;
    while (used < sizeof(buf) - 1) {
        struct pollfd ingress[2] = {{fd, POLLIN, 0}, {g_stop_fd, POLLIN, 0}};
        int ready = poll(ingress, 2, 4000);
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0 || ingress[1].revents) { close(fd); return NULL; }
        ssize_t n = recv(fd, buf + used, sizeof(buf) - 1 - used, MSG_DONTWAIT);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { close(fd); return NULL; }
        used += (size_t)n;
        buf[used] = '\0';
        if (strchr(buf, '\n')) break;
    }
    if (!strchr(buf, '\n')) {
        send_http(fd, 414, "URI Too Long", "{\"ok\":false,\"error\":\"request_line_too_long\"}");
        close(fd);
        return NULL;
    }
    char method[16] = {0}, target[1024] = {0};
    if (sscanf(buf, "%15s %1023s", method, target) < 2) {
        close(fd);
        return NULL;
    }
    char *qmark = strchr(target, '?');
    const char *query = "";
    if (qmark) {
        *qmark = '\0';
        query = qmark + 1;
    }

    if (strcmp(method, "GET") == 0 && (strcmp(target, "/healthz") == 0 || strcmp(target, "/v1/spine/status") == 0)) {
        double rss = 0.0, hwm = 0.0;
        read_proc_rss_mib(&rss, &hwm);
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        int aw = organ_is_awake_locked();
        uint64_t wakes = g_organ_wakes, sleeps = g_organ_sleeps;
        double lw = g_last_wake_ms;
        uint64_t rn = g_req_native, rp = g_req_proxied;
        unsigned int active = g_active_requests;
        uint64_t gh = g_ghost_hits, gm = g_ghost_misses, gs = g_ghost_saved;
        int entries = 0;
        for (int i = 0; i < MAX_GHOST_SLOTS; i++) entries += g_ghost[i].used;
        pthread_mutex_unlock(&g_mu);
        char out[1024];
        snprintf(
            out, sizeof(out),
            "{\"ok\":true,\"engine\":\"chimera-micronucleus-c11\",\"pid\":%d,\"port\":%d,"
            "\"rss_mib\":%.3f,\"hwm_mib\":%.3f,\"uptime_s\":%ld,"
            "\"python_organ_state\":\"%s\",\"python_organ_port\":%d,"
            "\"python_organ_rss_when_sleeping_mib\":0.0,"
            "\"organ_wakes\":%llu,\"organ_sleeps\":%llu,\"last_wake_ms\":%.2f,"
            "\"requests_native\":%llu,\"requests_proxied\":%llu,\"active_requests\":%u,"
            "\"ghost_ring\":{\"entries\":%d,\"hits\":%llu,\"misses\":%llu,\"bytes_saved\":%llu}}",
            (int)getpid(), g_port, rss, hwm, (long)(time(NULL) - g_started_at),
            !g_organ_argv && g_organ_port > 0 ? "external" : (aw ? "awake" : "sleeping_0_bytes"), g_organ_port,
            (unsigned long long)wakes, (unsigned long long)sleeps, lw,
            (unsigned long long)rn, (unsigned long long)rp, active,
            entries, (unsigned long long)gh, (unsigned long long)gm, (unsigned long long)gs
        );
        send_http(fd, 200, "OK", out);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "GET") == 0 && strcmp(target, "/.well-known/chimera.json") == 0) {
        serve_public_beacon(fd);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "GET") == 0 && strcmp(target, "/v1/nixl/hormones") == 0) {
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        pthread_mutex_unlock(&g_mu);
        handle_nixl_hormones(fd);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "GET") == 0 && strcmp(target, "/v1/peer/telemetry") == 0) {
        double rss = 0.0, hwm = 0.0, load1 = 0.0, mem_gb = 0.0;
        read_proc_rss_mib(&rss, &hwm);
        read_host_telemetry(&load1, &mem_gb);
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        pthread_mutex_unlock(&g_mu);
        char out[512];
        snprintf(
            out, sizeof(out),
            "{\"ok\":true,\"engine\":\"chimera-micronucleus-c11\",\"pid\":%d,"
            "\"rss_mib\":%.3f,\"hwm_mib\":%.3f,\"load_1m\":%.2f,\"mem_avail_gb\":%.2f,"
            "\"zero_python_hot_path\":true}",
            (int)getpid(), rss, hwm, load1, mem_gb
        );
        send_http(fd, 200, "OK", out);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "GET") == 0 && strcmp(target, "/v1/ghost/get") == 0) {
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        pthread_mutex_unlock(&g_mu);
        handle_ghost_get(fd, query);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "POST") == 0 && strcmp(target, "/v1/spine/sleep-organ") == 0) {
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        int slept = organ_sleep_locked();
        const char *state = !g_organ_argv && g_organ_port > 0 ? "external" :
                            (organ_is_awake_locked() ? "awake" : "sleeping_0_bytes");
        pthread_mutex_unlock(&g_mu);
        char out[128];
        snprintf(out, sizeof(out), "{\"ok\":true,\"slept\":%s,\"python_organ_state\":\"%s\"}",
                 slept ? "true" : "false", state);
        send_http(fd, 200, "OK", out);
        close(fd);
        return NULL;
    }

    if (strcmp(method, "POST") == 0 && strcmp(target, "/v1/spine/shutdown") == 0) {
        pthread_mutex_lock(&g_mu);
        g_req_native++;
        pthread_mutex_unlock(&g_mu);
        begin_shutdown();
        send_http(fd, 200, "OK", "{\"ok\":true,\"shutting_down\":true}");
        close(fd);
        return NULL;
    }

    int up = open_organ();
    if (up < 0) {
        send_http(fd, 503, "Service Unavailable", "{\"ok\":false,\"error\":\"organ_unavailable\"}");
    } else {
        int completed = relay_request(fd, up, buf, used);
        close(up);
        finish_request(completed);
    }
    close(fd);
    return NULL;
}

static void client_finished(void) {
    pthread_mutex_lock(&g_mu);
    if (--g_client_threads == 0) pthread_cond_broadcast(&g_clients_done);
    pthread_mutex_unlock(&g_mu);
}

static void *client_thread(void *arg) {
    serve_client(arg);
    client_finished();
    return NULL;
}

static void on_sig(int sig) {
    (void)sig;
    begin_shutdown();
}

typedef struct {
    int type;
    struct sockaddr_storage addr;
} ActivationEndpoint;

/* A service cannot claim two inherited descriptors for the same IP, port and type. */
static int same_endpoint(const ActivationEndpoint *a, const ActivationEndpoint *b) {
    if (a->type != b->type || a->addr.ss_family != b->addr.ss_family) return 0;
    if (a->addr.ss_family == AF_INET) {
        const struct sockaddr_in *left = (const struct sockaddr_in *)&a->addr;
        const struct sockaddr_in *right = (const struct sockaddr_in *)&b->addr;
        return left->sin_port == right->sin_port &&
               left->sin_addr.s_addr == right->sin_addr.s_addr;
    }
    const struct sockaddr_in6 *left = (const struct sockaddr_in6 *)&a->addr;
    const struct sockaddr_in6 *right = (const struct sockaddr_in6 *)&b->addr;
    return left->sin6_port == right->sin6_port &&
           left->sin6_scope_id == right->sin6_scope_id &&
           IN6_ARE_ADDR_EQUAL(&left->sin6_addr, &right->sin6_addr);
}

enum { MAX_ACTIVATION_LISTENERS = 64 };

/* Validate the manager's inherited set before touching any descriptor. */
static int inherited_listeners(struct pollfd listeners[]) {
    const char *owner = getenv("LISTEN_PID");
    const char *count = getenv("LISTEN_FDS");
    char pid_text[32];
    char *end = NULL;
    snprintf(pid_text, sizeof(pid_text), "%ld", (long)getpid());
    if (!owner || strcmp(owner, pid_text) != 0 || !count) return -1;
    long n = strtol(count, &end, 10);
    if (end == count || *end != '\0' || n < 1 || n > MAX_ACTIVATION_LISTENERS) return -1;

    ActivationEndpoint endpoints[MAX_ACTIVATION_LISTENERS];
    for (int i = 0; i < n; ++i) {
        int fd = 3 + i, type = 0;
        socklen_t size = sizeof(type);
        struct sockaddr_storage local = {0};
        socklen_t addr_len = sizeof(local);
        if (getsockname(fd, (struct sockaddr *)&local, &addr_len) != 0 ||
            (local.ss_family != AF_INET && local.ss_family != AF_INET6) ||
            getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size) != 0) return -1;
        if ((local.ss_family == AF_INET && !((struct sockaddr_in *)&local)->sin_port) ||
            (local.ss_family == AF_INET6 && !((struct sockaddr_in6 *)&local)->sin6_port)) {
            return -1;
        }
        endpoints[i] = (ActivationEndpoint){.type = type, .addr = local};
        for (int prev = 0; prev < i; ++prev) {
            if (same_endpoint(&endpoints[i], &endpoints[prev])) return -1;
        }
        if (type == SOCK_STREAM) {
            int accepting = 0;
            size = sizeof(accepting);
            if (getsockopt(fd, SOL_SOCKET, SO_ACCEPTCONN, &accepting, &size) != 0 || !accepting) return -1;
        } else if (type == SOCK_DGRAM) {
            struct sockaddr_storage peer;
            socklen_t peer_len = sizeof(peer);
            if (getpeername(fd, (struct sockaddr *)&peer, &peer_len) == 0 ||
                errno != ENOTCONN) return -1;
        } else {
            return -1;
        }
        listeners[i] = (struct pollfd){.fd = fd, .events = POLLIN};
    }
    return (int)n;
}

/* A service manager holds the same listening sockets across activations. Leave queued
 * TCP connections and UDP datagrams untouched so the original handlers see their
 * actual peers. exec keeps LISTEN_PID valid and leaves no second resident process. */
static int activate_listeners(char **command) {
    struct pollfd listeners[MAX_ACTIVATION_LISTENERS];
    int n = inherited_listeners(listeners);
    if (!command[0] || n < 1) return 2;
    for (int i = 0; i < n; ++i) {
        int fd = listeners[i].fd;
        int flags = fcntl(fd, F_GETFD);
        if (flags < 0 || fcntl(fd, F_SETFD, flags & ~FD_CLOEXEC) < 0) return 2;
    }
    /* Atomically unblock service-stop signals while waiting on an idle listener set. */
    sigset_t stop_signals, previous_mask, wait_mask;
    sigemptyset(&stop_signals);
    sigaddset(&stop_signals, SIGTERM);
    sigaddset(&stop_signals, SIGINT);
    if (sigprocmask(SIG_BLOCK, &stop_signals, &previous_mask) != 0) return 1;
    wait_mask = previous_mask;
    sigdelset(&wait_mask, SIGTERM);
    sigdelset(&wait_mask, SIGINT);
    while (!g_shutdown) {
        int ready = ppoll(listeners, (nfds_t)n, NULL, &wait_mask);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0) return 1;
        for (int i = 0; i < n; ++i) {
            if (listeners[i].revents & (POLLERR | POLLHUP | POLLNVAL)) return 1;
            if (listeners[i].revents & POLLIN) {
                if (sigprocmask(SIG_SETMASK, &previous_mask, NULL) != 0) return 1;
                if (g_shutdown) return 0;
                execvp(command[0], command);
                perror("exec service");
                return 1;
            }
        }
    }
    return 0;
}

#ifdef CHIMERA_PHANTOM_IDLE
static int inherited_fd(const char *value) {
    if (!value || *value < '0' || *value > '9') return -1;
    char *end = NULL;
    errno = 0;
    long number = strtol(value, &end, 10);
    if (errno || *end || number <= STDERR_FILENO || number > INT_MAX) return -1;
    return (int)number;
}

static int local_endpoint(const struct sockaddr_storage *addr) {
    if (addr->ss_family == AF_INET) {
        const struct sockaddr_in *ip = (const struct sockaddr_in *)addr;
        return (ntohl(ip->sin_addr.s_addr) >> 24) == 127;
    }
    if (addr->ss_family == AF_INET6) {
        const struct in6_addr *ip = &((const struct sockaddr_in6 *)addr)->sin6_addr;
        return IN6_IS_ADDR_LOOPBACK(ip) || (IN6_IS_ADDR_V4MAPPED(ip) && ip->s6_addr[12] == 127);
    }
    return 0;
}

/* A supervisor supplies open application sockets. Check identities because dup()
 * can assign two different descriptor numbers to one kernel socket. */
static int watch_local_streams(char **args, struct pollfd *fds, int count) {
    struct stat ids[MAX_ACTIVATION_LISTENERS];
    for (int i = 0; i < count; ++i) {
        int fd = inherited_fd(args[i]), protocol = 0;
        socklen_t size = sizeof(protocol);
        struct sockaddr_storage local, peer;
        socklen_t local_len = sizeof(local), peer_len = sizeof(peer);
        if (fd < 0 || fstat(fd, &ids[i]) != 0 || !S_ISSOCK(ids[i].st_mode) ||
            getsockopt(fd, SOL_SOCKET, SO_PROTOCOL, &protocol, &size) != 0 || protocol != IPPROTO_TCP ||
            getsockname(fd, (struct sockaddr *)&local, &local_len) != 0 || !local_endpoint(&local) ||
            getpeername(fd, (struct sockaddr *)&peer, &peer_len) != 0 || !local_endpoint(&peer)) return -1;
        for (int k = 0; k < i; ++k) {
            if (ids[k].st_dev == ids[i].st_dev && ids[k].st_ino == ids[i].st_ino) return -1;
        }
        fds[i] = (struct pollfd){.fd = fd, .events = POLLIN | POLLPRI | POLLRDHUP};
    }
    return 0;
}

static int idle_phantom(int argc, char **argv) {
    if (argc < 3) return 2;
    int fd = inherited_fd(argv[2]);
    if (fd < 0) return 2;
    struct pollfd fds[2 + 2 * MAX_ACTIVATION_LISTENERS] = {
        {STDIN_FILENO, POLLIN, 0}, {fd, POLLIN, 0}
    };
    int arg = 3, listeners = 0;
    if (arg < argc && strcmp(argv[arg], "--watch-listeners") == 0) {
        listeners = inherited_listeners(fds + 2);
        if (listeners < 0 || (fd >= 3 && fd < 3 + listeners)) return 2;
        ++arg;
    }
    int first_stream = 2 + listeners, count = 0;
    if (arg < argc) {
        if (strcmp(argv[arg++], "--watch-streams") != 0) return 2;
        count = argc - arg;
        if (count < 1 || count > MAX_ACTIVATION_LISTENERS ||
            watch_local_streams(argv + arg, fds + first_stream, count) != 0) return 2;
    }
    return phantom_idle_run(fds, (nfds_t)(first_stream + count), (nfds_t)first_stream, &g_shutdown);
}
#endif

static int parse_listen_port(const char *value, int *port) {
    if (!value || *value < '0' || *value > '9') return -1;
    char *end = NULL;
    errno = 0;
    long number = strtol(value, &end, 10);
    if (errno || *end != '\0' || number > UINT16_MAX) return -1;
    *port = (int)number;
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);
    g_started_at = time(NULL);
    if (argc > 1 && strcmp(argv[1], "--idle-phantom") == 0) {
#ifdef CHIMERA_PHANTOM_IDLE
        return idle_phantom(argc, argv);
#else
        return 2;
#endif
    }
    if (argc > 1 && strcmp(argv[1], "--activate-listeners") == 0) {
        if (argc < 4 || strcmp(argv[2], "--") != 0) return 2;
        return activate_listeners(&argv[3]);
    }

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--port") == 0) {
            if (++i >= argc || parse_listen_port(argv[i], &g_port) != 0) return 2;
        } else if (strcmp(argv[i], "--organ-port") == 0 && i + 1 < argc) {
            g_organ_port = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--idle-secs") == 0 && i + 1 < argc) {
            g_idle_secs = atoi(argv[++i]);
            if (g_idle_secs < 1) g_idle_secs = 1;
        } else if (strcmp(argv[i], "--nixl-path") == 0 && i + 1 < argc) {
            strncpy(g_nixl_path, argv[++i], sizeof(g_nixl_path) - 1);
        } else if (strcmp(argv[i], "--organ-cmd") == 0 && i + 1 < argc) {
            g_organ_argv = &argv[i + 1];
            break;
        }
    }

    int srv = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (srv < 0) return 1;
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)g_port);
    inet_pton(AF_INET, "127.0.0.1", &sa.sin_addr);
    if (bind(srv, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(srv, 64) != 0) {
        close(srv);
        return 2;
    }
    socklen_t address_size = sizeof(sa);
    if (getsockname(srv, (struct sockaddr *)&sa, &address_size) != 0 ||
        address_size != sizeof(sa) || sa.sin_family != AF_INET) {
        close(srv);
        return 2;
    }
    g_port = ntohs(sa.sin_port);
    g_stop_fd = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    if (g_stop_fd < 0) { close(srv); return 1; }

    pthread_t rt;
    if (pthread_create(&rt, NULL, reaper_thread, NULL) != 0) { close(srv); return 1; }

    double rss = 0.0, hwm = 0.0;
    read_proc_rss_mib(&rss, &hwm);
    printf("{\"ok\":true,\"event\":\"chimera_spine_ready\",\"engine\":\"chimera-micronucleus-c11\",\"pid\":%d,\"port\":%d,\"boot_rss_mib\":%.3f}\n",
           (int)getpid(), g_port, rss);
    fflush(stdout);

    while (!g_shutdown) {
        struct pollfd listeners[2] = {{srv, POLLIN, 0}, {g_stop_fd, POLLIN, 0}};
        int ready = poll(listeners, 2, -1);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0 || listeners[1].revents || g_shutdown ||
            (listeners[0].revents & (POLLERR | POLLHUP | POLLNVAL))) break;
        int cfd = accept4(srv, NULL, NULL, SOCK_CLOEXEC);
        if (cfd < 0) continue;
        if (g_shutdown) { close(cfd); break; }
        int *pfd = (int *)malloc(sizeof(int));
        if (!pfd) { close(cfd); continue; }
        *pfd = cfd;
        pthread_t ct;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        pthread_mutex_lock(&g_mu);
        g_client_threads++;
        pthread_mutex_unlock(&g_mu);
        if (pthread_create(&ct, &attr, client_thread, pfd) != 0) {
            close(cfd);
            free(pfd);
            client_finished();
        }
        pthread_attr_destroy(&attr);
    }

    begin_shutdown();
    close(srv);
    pthread_mutex_lock(&g_mu);
    while (g_client_threads) pthread_cond_wait(&g_clients_done, &g_mu);
    pthread_mutex_unlock(&g_mu);
    pthread_join(rt, NULL);
    pthread_mutex_lock(&g_mu);
    organ_sleep_locked();
    for (int i = 0; i < MAX_GHOST_SLOTS; i++) free(g_ghost[i].data);
    pthread_mutex_unlock(&g_mu);
    return 0;
}
