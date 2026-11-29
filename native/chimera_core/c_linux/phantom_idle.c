/* Authenticated PHANTOM keepalives for an already connected peer socket.
 * The Python transport remains responsible for negotiation and application data. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "phantom_idle.h"

#include <errno.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <openssl/core_names.h>
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/params.h>

enum { INNER_HEADER = 12, PING_SIZE = 20, TAG_SIZE = 16, KEY_SIZE = 32 };
enum { IDLE_DROP, IDLE_PONG, IDLE_HANDOFF, IDLE_ERROR };
enum { RESUME_PYTHON = 75 };

static const uint64_t direction_bit = UINT64_C(1) << 63;

typedef struct {
    uint8_t id[4], key[KEY_SIZE];
    uint64_t next_tx, last_tx, last_rx;
    uint64_t last_rx_ns, received_bytes, sent_bytes;
    int report_handoff;
    EVP_MAC_CTX *tag, *stream;
    EVP_CIPHER_CTX *cipher;
} IdleSession;

static uint64_t get_u64(const uint8_t *bytes) {
    uint64_t value = 0;
    for (size_t i = 0; i < 8; ++i) value = (value << 8) | bytes[i];
    return value;
}

static void put_u64(uint8_t *bytes, uint64_t value) {
    for (int i = 7; i >= 0; --i) {
        bytes[i] = (uint8_t)value;
        value >>= 8;
    }
}

static int connected_udp(int fd) {
    struct sockaddr_storage peer;
    socklen_t peer_size = sizeof(peer);
    int type = 0, protocol = 0;
    socklen_t size = sizeof(int);
    return fd > STDERR_FILENO
        && getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size) == 0 && type == SOCK_DGRAM
        && getsockopt(fd, SOL_SOCKET, SO_PROTOCOL, &protocol, &size) == 0 && protocol == IPPROTO_UDP
        && getpeername(fd, (struct sockaddr *)&peer, &peer_size) == 0
        && (peer.ss_family == AF_INET || peer.ss_family == AF_INET6);
}

static EVP_MAC_CTX *new_mac(const char *name) {
    EVP_MAC *mac = EVP_MAC_fetch(NULL, name, NULL);
    if (!mac) return NULL;
    EVP_MAC_CTX *ctx = EVP_MAC_CTX_new(mac);
    EVP_MAC_free(mac);
    return ctx;
}

static int read_state(IdleSession *session, volatile sig_atomic_t *stopping) {
    uint8_t state[64] = {0};
    size_t received = 0;
    struct stat st;
    if (fstat(STDIN_FILENO, &st) || !S_ISFIFO(st.st_mode)) return 0;
    while (received < sizeof(state) && !*stopping) {
        ssize_t n = read(STDIN_FILENO, state + received, sizeof(state) - received);
        if (n > 0) received += (size_t)n;
        else if (n == 0 || errno != EINTR) break;
    }
    session->report_handoff = received == sizeof(state) && memcmp(state, "PHI2", 4) == 0;
    int ok = received == sizeof(state) && (memcmp(state, "PHI1", 4) == 0 || session->report_handoff);
    if (ok && session->report_handoff)
        ok = fstat(STDOUT_FILENO, &st) == 0 && S_ISFIFO(st.st_mode);
    if (ok) {
        memcpy(session->id, state + 4, 4);
        session->next_tx = get_u64(state + 8);
        session->last_tx = get_u64(state + 16);
        session->last_rx = get_u64(state + 24);
        memcpy(session->key, state + 32, KEY_SIZE);
        ok = session->next_tx > 0 && session->next_tx <= session->last_tx
            && session->last_tx < direction_bit && session->last_rx < direction_bit;
    }
    OPENSSL_cleanse(state, sizeof(state));
    return ok;
}

static int write_handoff(const IdleSession *session) {
    uint8_t record[48] = {'P', 'H', 'R', '1'};
    memcpy(record + 4, session->id, sizeof(session->id));
    put_u64(record + 8, session->last_tx);
    put_u64(record + 16, session->last_rx);
    put_u64(record + 24, session->last_rx_ns);
    put_u64(record + 32, session->received_bytes);
    put_u64(record + 40, session->sent_bytes);
    ssize_t written;
    do {
        written = write(STDOUT_FILENO, record, sizeof(record));
    } while (written < 0 && errno == EINTR);
    return written == (ssize_t)sizeof(record);
}

static int blake_mac(EVP_MAC_CTX *ctx, const uint8_t *key, const uint8_t *data,
                     size_t length, uint8_t *custom, uint8_t *out, size_t wanted) {
    OSSL_PARAM params[3];
    size_t index = 0, written = 0;
    params[index++] = OSSL_PARAM_construct_size_t(OSSL_MAC_PARAM_SIZE, &wanted);
    if (custom) params[index++] = OSSL_PARAM_construct_octet_string(OSSL_MAC_PARAM_CUSTOM, custom, 16);
    params[index] = OSSL_PARAM_construct_end();
    return EVP_MAC_init(ctx, key, KEY_SIZE, params) == 1
        && (!length || EVP_MAC_update(ctx, data, length) == 1)
        && EVP_MAC_final(ctx, out, &written, wanted) == 1 && written == wanted;
}

static int crypt_ping(IdleSession *session, int fast, uint8_t *data, const uint8_t *nonce) {
    if (fast) {
        /* ChaCha state words 12..15 match counter=1 and nonce="PH9N" + wire nonce. */
        uint8_t iv[16] = {1, 0, 0, 0, 'P', 'H', '9', 'N'};
        uint8_t tail[EVP_MAX_BLOCK_LENGTH];
        int count = 0, final_count = 0;
        memcpy(iv + 8, nonce, 8);
        return EVP_EncryptInit_ex(session->cipher, EVP_chacha20(), NULL, session->key, iv) == 1
            && EVP_EncryptUpdate(session->cipher, data, &count, data, PING_SIZE) == 1
            && count == PING_SIZE && EVP_EncryptFinal_ex(session->cipher, tail, &final_count) == 1
            && final_count == 0;
    }

    /* This frame fits the first block of Python's personalized BLAKE2b stream. */
    uint8_t personal[16] = {0}, block[64];
    memcpy(personal, nonce, 8);
    int ok = blake_mac(session->stream, session->key, NULL, 0, personal, block, sizeof(block));
    if (ok) {
        for (size_t i = 0; i < PING_SIZE; ++i) data[i] ^= block[i];
    }
    OPENSSL_cleanse(block, sizeof(block));
    return ok;
}

static int classify(IdleSession *session, uint8_t *packet, size_t len) {
    if (len < 16 + TAG_SIZE) return IDLE_DROP;
    int fast = memcmp(packet, "PH9N", 4) == 0;
    if (!fast && memcmp(packet, "PH5E", 4) != 0) return IDLE_DROP;
    size_t header = fast ? 17 : 16;
    if (len < header + TAG_SIZE || memcmp(packet + 4, session->id, 4)) return IDLE_DROP;
    uint8_t *nonce = packet + header - 8;
    uint64_t counter = get_u64(nonce);
    if (!(counter & direction_bit)) return IDLE_DROP;
    counter &= ~direction_bit;
    size_t signed_len = len - TAG_SIZE;
    uint8_t tag[TAG_SIZE];
    if (!blake_mac(session->tag, session->key, packet, signed_len, NULL, tag, sizeof(tag))) return IDLE_ERROR;
    if (CRYPTO_memcmp(tag, packet + signed_len, TAG_SIZE)) return IDLE_DROP;
    if ((!fast || packet[8] == 0) && signed_len < header + INNER_HEADER) return IDLE_DROP;
    if (signed_len != header + PING_SIZE || (fast && packet[8] != 0)) return IDLE_HANDOFF;

    uint8_t *inner = packet + header;
    if (!crypt_ping(session, fast, inner, nonce)) return IDLE_ERROR;
    if (inner[0] != 7 || inner[1] || inner[2] || inner[3] || inner[4] || inner[5] || inner[10] || inner[11])
        return IDLE_HANDOFF;
    if (counter <= session->last_rx) return IDLE_DROP;
    if (session->next_tx > session->last_tx) return IDLE_HANDOFF;

    inner[0] = 8;
    put_u64(nonce, session->next_tx++);
    if (!crypt_ping(session, fast, inner, nonce)
        || !blake_mac(session->tag, session->key, packet, signed_len, NULL, packet + signed_len, TAG_SIZE))
        return IDLE_ERROR;
    session->last_rx = counter;
    return IDLE_PONG;
}

static int service_sockets(struct pollfd fds[], nfds_t count, nfds_t first_stream,
                           IdleSession *session, volatile sig_atomic_t *stopping) {
    uint8_t packet[65536];
    int fd = fds[1].fd;
    while (!*stopping) {
        int ready = poll(fds, count, 1000);
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0) return 1;
        if (*stopping || fds[0].revents) return 0;
        /* Only the application owner consumes service data, EOF and SO_ERROR.
         * Return without changing a stream's blocking mode or socket options. */
        for (nfds_t i = 1; i < count; ++i) {
            if (fds[i].revents & POLLNVAL) return 1;
            if (i < first_stream && (fds[i].revents & (POLLERR | POLLHUP))) return 1;
        }
        for (nfds_t i = 2; i < count; ++i) {
            if (fds[i].revents) return RESUME_PYTHON;
        }
        if (!(fds[1].revents & POLLIN)) continue;

        ssize_t size = recv(fd, packet, sizeof(packet), MSG_PEEK | MSG_DONTWAIT);
        if (size < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (size < 0) return 1;
        int action = classify(session, packet, (size_t)size);
        if (action == IDLE_HANDOFF) return RESUME_PYTHON;
        if (action == IDLE_ERROR) return 1;

        uint8_t discard;
        /* The supervisor lent exclusive read ownership. MSG_TRUNC returns the
         * original datagram length while consuming only the queued packet. */
        ssize_t taken;
        do {
            taken = recv(fd, &discard, 1, MSG_TRUNC | MSG_DONTWAIT);
        } while (taken < 0 && errno == EINTR);
        if (taken != size) return 1;
        session->received_bytes += (uint64_t)taken;
        if (action == IDLE_PONG) {
            if (session->report_handoff) {
                struct timespec now;
                if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 1;
                session->last_rx_ns = (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
            }
            ssize_t written;
            do {
                written = send(fd, packet, (size_t)size, MSG_DONTWAIT | MSG_NOSIGNAL);
            } while (written < 0 && errno == EINTR);
            if (written != size && !(written < 0 && errno == EAGAIN)) return 1;
            if (written > 0) session->sent_bytes += (uint64_t)written;
        }
    }
    return 0;
}

int phantom_idle_run(struct pollfd fds[], nfds_t count, nfds_t first_stream,
                     volatile sig_atomic_t *stopping) {
    IdleSession session = {0};
    int result = 2;
    if (first_stream >= 2 && first_stream <= count && fds[0].fd == STDIN_FILENO &&
        connected_udp(fds[1].fd) && read_state(&session, stopping)) {
        session.tag = new_mac("BLAKE2SMAC");
        session.stream = new_mac("BLAKE2BMAC");
        session.cipher = EVP_CIPHER_CTX_new();
        result = session.tag && session.stream && session.cipher
            ? service_sockets(fds, count, first_stream, &session, stopping) : 1;
        if (result == RESUME_PYTHON && session.report_handoff && !write_handoff(&session))
            result = 1;
    }
    EVP_CIPHER_CTX_free(session.cipher);
    EVP_MAC_CTX_free(session.stream);
    EVP_MAC_CTX_free(session.tag);
    OPENSSL_cleanse(&session, sizeof(session));
    return result;
}
