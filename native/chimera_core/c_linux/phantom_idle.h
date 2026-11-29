#ifndef CHIMERA_PHANTOM_IDLE_H
#define CHIMERA_PHANTOM_IDLE_H

#include <poll.h>
#include <signal.h>

/* Take exclusive read ownership of one connected UDP socket for an established
 * server session. The caller retains a descriptor for the same open socket.
 * stdin must be a private pipe. Its 64-byte state record contains "PHI1" or "PHI2", a
 * 32-bit session ID, the first and last reserved server counters, the last
 * accepted client counter, and a 32-byte session key. Integers are big-endian.
 * Reserved counters may never be reused, including after a crash. Closing the
 * pipe stops the loop. Poll slots 0 and 1 hold stdin and the session socket.
 * Service listeners precede first_stream. Remaining slots watch connected
 * loopback TCP sockets owned by the caller. Exit 75 hands back queued work,
 * including stream data, EOF or a socket error, for the owner to handle.
 * The caller preserves the stream's protocol state and retransmit deadlines.
 * PHI2 also requires a stdout pipe. Before exit 75 it writes 48 bytes:
 * "PHR1", session ID, last reserved server counter, highest accepted client
 * counter, CLOCK_MONOTONIC nanoseconds at the latest accepted ping (0 if none),
 * consumed UDP bytes and successfully transmitted UDP bytes. The session ID
 * is 32 bits and the five following integers are 64 bits in network order.
 * Exit 0 means graceful stop. This operation opens no network ports.
 */
int phantom_idle_run(struct pollfd fds[], nfds_t count, nfds_t first_stream,
                     volatile sig_atomic_t *stopping);

#endif
