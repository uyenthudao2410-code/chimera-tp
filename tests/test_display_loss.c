/* Reproduce one lost tail segment on a private, synthetic TCP stream.
 *
 * Build: cc -O2 -Wall -Wextra -Werror tests/test_display_loss.c -o /tmp/display-loss
 * Run inside a fresh, isolated loopback namespace. No routing changes, raw
 * sockets, host qdisc changes or privileged daemon are required. A temporary
 * constant reject filter is attached only to one of this test's own sockets.
 * TCP_INFO verifies retransmission, including the control cases.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <linux/filter.h>
#include <linux/tcp.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void require(bool ok, const char *label)
{
    if (!ok) {
        fprintf(stderr, "test failed at %s (errno=%d)\n", label, errno);
        exit(EXIT_FAILURE);
    }
}

static uint64_t now_us(void)
{
    struct timespec t;
    require(clock_gettime(CLOCK_MONOTONIC, &t) == 0, "clock");
    return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000;
}

static void delay_us(uint64_t us)
{
    struct timespec t = { .tv_sec = us / 1000000, .tv_nsec = (us % 1000000) * 1000 };
    while (nanosleep(&t, &t) != 0)
        require(errno == EINTR, "delay");
}

static void option(int fd, int level, int name, int value)
{
    require(setsockopt(fd, level, name, &value, sizeof(value)) == 0, "socket option");
}

static uint32_t retransmits(int fd)
{
    struct tcp_info info = {0};
    socklen_t n = sizeof(info);
    require(getsockopt(fd, IPPROTO_TCP, TCP_INFO, &info, &n) == 0 &&
            n >= __builtin_offsetof(struct tcp_info, tcpi_total_retrans) + sizeof(uint32_t),
            "TCP_INFO");
    return info.tcpi_total_retrans;
}

static void connect_pair(int *client, int *server)
{
    struct sockaddr_in a = {
        .sin_family = AF_INET, .sin_addr = { .s_addr = htonl(INADDR_LOOPBACK) }
    };
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    require(listener >= 0, "listener");
    require(bind(listener, (struct sockaddr *)&a, sizeof(a)) == 0, "loopback");
    require(listen(listener, 1) == 0, "listen");
    socklen_t len = sizeof(a);
    require(getsockname(listener, (struct sockaddr *)&a, &len) == 0, "listener port");
    *client = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    require(*client >= 0, "client");
    require(connect(*client, (struct sockaddr *)&a, sizeof(a)) == 0, "connect");
    *server = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
    require(*server >= 0, "accept");
    close(listener);
    option(*client, IPPROTO_TCP, TCP_NODELAY, 1);
    option(*server, IPPROTO_TCP, TCP_NODELAY, 1);
}

static void deliver(int tx, int rx, unsigned char byte, size_t n, bool lose)
{
    unsigned char data[600];
    require(n && n <= sizeof(data), "write size");
    memset(data, byte, n);
    if (lose) {
        struct sock_filter drop[] = { BPF_STMT(BPF_RET | BPF_K, 0) };
        struct sock_fprog program = { .len = 1, .filter = drop };
        require(setsockopt(rx, SOL_SOCKET, SO_ATTACH_FILTER, &program, sizeof(program)) == 0,
                "arm one receive gap");
    }
    require(send(tx, data, n, MSG_NOSIGNAL) == (ssize_t)n, "send");
    if (lose) {
        delay_us(1000);
        option(rx, SOL_SOCKET, SO_DETACH_FILTER, 0);
    }
}

static void read_record(int fd, unsigned char byte, size_t n)
{
    unsigned char data[600];
    require(n && n <= sizeof(data), "read size");
    require(recv(fd, data, n, MSG_WAITALL) == (ssize_t)n, "ordered record");
    for (size_t i = 0; i < n; ++i)
        require(data[i] == byte, "record content");
}

static void run(int round, int direction, int pulses)
{
    int client, server;
    connect_pair(&client, &server);
    /* Establish a small, measured RTT and flush the reset in both directions. */
    deliver(client, server, 'R', 55, false);
    read_record(server, 'R', 55);
    deliver(server, client, 'Z', 580, false);
    read_record(client, 'Z', 580);
    option(client, IPPROTO_TCP, TCP_QUICKACK, 1);
    option(server, IPPROTO_TCP, TCP_QUICKACK, 1);
    delay_us(3000);
    uint32_t before_in = retransmits(client), before_out = retransmits(server);
    uint64_t start = now_us(), paint = 0;
    int sent = 0, returned = 0;
    bool image = false;
    uint64_t shown = 0;
    deliver(client, server, 'K', 55, direction == 1);
    for (;;) {
        uint64_t now = now_us();
        require(now - start < 1200000, "delivery timeout");
        if (shown && returned == sent)
            break;
        if (paint && !image && now >= paint) {
            image = true;
            deliver(server, client, 'F', 580, direction == 2);
        }
        if (!shown && sent < pulses && now - start >= (uint64_t)(20000 + sent * 7000)) {
            deliver(client, server, 'P', 15, false);
            ++sent;
        }
        struct pollfd sockets[] = {{client, POLLIN, 0}, {server, POLLIN, 0}};
        int count = poll(sockets, 2, 1);
        if (count < 0 && errno == EINTR)
            continue;
        require(count >= 0, "poll");
        if (sockets[1].revents & POLLIN) {
            if (!paint) {
                read_record(server, 'K', 55);
                paint = now_us() + 9000;
            } else {
                read_record(server, 'P', 15);
                deliver(server, client, 'Q', 11, false);
            }
        }
        if (sockets[0].revents & POLLIN) {
            unsigned char kind;
            require(recv(client, &kind, 1, MSG_PEEK) == 1, "reply");
            if (kind == 'F') {
                require(!shown && image, "single image");
                read_record(client, 'F', 580);
                shown = now_us();
            } else {
                read_record(client, 'Q', 11);
                require(++returned <= sent, "feedback count");
            }
        }
    }
    uint32_t in = retransmits(client) - before_in, out = retransmits(server) - before_out;
    require((in != 0) == (direction == 1) && (out != 0) == (direction == 2), "loss direction");
    printf("%d,%d,%d,%d,%u,%u,%llu\n", round, direction, pulses, sent, in, out,
           (unsigned long long)(shown - start));
    close(server);
    close(client);
}

int main(void)
{
    alarm(110);
    puts("round,loss,max_probes,probes,tx_retrans,rx_retrans,elapsed_us");
    for (int r = 0; r < 12; ++r)
        for (int i = 0; i < 3; ++i)
            for (int p = 0; p < 4; ++p)
                run(r, (i + r) % 3, (r % 2) ? 3 - p : p);
    return 0;
}
