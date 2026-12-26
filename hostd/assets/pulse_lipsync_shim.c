/* Midio PulseAudio / PipeWire-Pulse Lip-Sync Shim for Chromium TV Kiosk
 *
 * Når TV-strømming (NRK TV, Netflix, Prime Video, Disney+) rutes synkront til
 * AirPlay 2 + HDMI/Bluetooth via OwnTone (~2,20 s protokollbuffer), rapporterer
 * midio_input_bus normalt ~0 ms sink-latens til Chromium, slik at videobildet på
 * HDMI vises ~2,20 s før lyden.
 *
 * Ved å legge til aktiv forsinkelse fra /run/midio/tv_streaming_audio_delay_usec
 * i pa_stream_get_latency() for avspillingsstrømmer (PA_STREAM_PLAYBACK == 1),
 * forsinker Chromiums egen AudioClock / VideoRendererImpl automatisk videobildet
 * (inkludert Widevine DRM) slik at leppesynk på TV-en stemmer på millisekundet
 * med både HDMI og alle AirPlay 2-høyttalere – dynamisk i sanntid uten omstart.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef uint64_t pa_usec_t;
typedef struct pa_stream pa_stream;
typedef int (*pa_get_latency_fn)(const pa_stream *, pa_usec_t *, int *);
typedef int (*pa_get_direction_fn)(const pa_stream *);

#define PA_STREAM_PLAYBACK_DIR 1
#define MAX_EXTRA_DELAY_USEC   5000000ULL /* Maks 5.00 s sikkerhetsgrense */
#define POLL_INTERVAL_NS       120000000LL /* Les tmpfs-fil maks hver 120 ms */

static pa_get_latency_fn   g_real_get_latency   = NULL;
static pa_get_direction_fn g_real_get_direction = NULL;
static uint64_t            g_cached_extra_usec  = 0;
static int64_t             g_last_poll_ns       = 0;
static int                 g_poll_busy          = 0;

static const char *resolve_delay_file_path(void) {
    static const char *cached_path = NULL;
    if (cached_path != NULL) {
        return cached_path;
    }
    const char *env_p = getenv("MIDIO_PULSE_DELAY_FILE");
    cached_path = (env_p != NULL && env_p[0] != '\0')
        ? env_p
        : "/run/midio/tv_streaming_audio_delay_usec";
    return cached_path;
}

static uint64_t read_extra_delay_usec(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC_COARSE, &ts) == 0) {
        int64_t now_ns = (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
        int64_t prev_ns = __atomic_load_n(&g_last_poll_ns, __ATOMIC_RELAXED);
        if (prev_ns != 0 && (now_ns - prev_ns) < POLL_INTERVAL_NS) {
            return __atomic_load_n(&g_cached_extra_usec, __ATOMIC_RELAXED);
        }
        if (__atomic_exchange_n(&g_poll_busy, 1, __ATOMIC_ACQUIRE) == 0) {
            __atomic_store_n(&g_last_poll_ns, now_ns, __ATOMIC_RELAXED);
            uint64_t parsed_val = 0;
            int fd = open(resolve_delay_file_path(), O_RDONLY | O_CLOEXEC);
            if (fd >= 0) {
                char buf[32];
                ssize_t n = read(fd, buf, sizeof(buf) - 1);
                close(fd);
                if (n > 0) {
                    buf[n] = '\0';
                    char *endp = NULL;
                    long long v = strtoll(buf, &endp, 10);
                    if (endp != buf && v > 0) {
                        parsed_val = (uint64_t)v;
                        if (parsed_val > MAX_EXTRA_DELAY_USEC) {
                            parsed_val = MAX_EXTRA_DELAY_USEC;
                        }
                    }
                }
            }
            __atomic_store_n(&g_cached_extra_usec, parsed_val, __ATOMIC_RELEASE);
            __atomic_store_n(&g_poll_busy, 0, __ATOMIC_RELEASE);
            return parsed_val;
        }
    }
    return __atomic_load_n(&g_cached_extra_usec, __ATOMIC_RELAXED);
}

static void resolve_real_symbols(void) {
    if (__atomic_load_n(&g_real_get_latency, __ATOMIC_ACQUIRE) == NULL) {
        pa_get_latency_fn fn = (pa_get_latency_fn)dlvsym(RTLD_NEXT, "pa_stream_get_latency", "PULSE_0");
        if (fn == NULL) {
            fn = (pa_get_latency_fn)dlsym(RTLD_NEXT, "pa_stream_get_latency");
        }
        __atomic_store_n(&g_real_get_latency, fn, __ATOMIC_RELEASE);
    }
    if (__atomic_load_n(&g_real_get_direction, __ATOMIC_ACQUIRE) == NULL) {
        pa_get_direction_fn dfn = (pa_get_direction_fn)dlvsym(RTLD_NEXT, "pa_stream_get_direction", "PULSE_0");
        if (dfn == NULL) {
            dfn = (pa_get_direction_fn)dlsym(RTLD_NEXT, "pa_stream_get_direction");
        }
        __atomic_store_n(&g_real_get_direction, dfn, __ATOMIC_RELEASE);
    }
}

__attribute__((visibility("default")))
int pa_stream_get_latency(const pa_stream *s, pa_usec_t *r_usec, int *negative) {
    resolve_real_symbols();
    pa_get_latency_fn real_lat = __atomic_load_n(&g_real_get_latency, __ATOMIC_RELAXED);
    if (real_lat == NULL) {
        return -1;
    }
    int rc = real_lat(s, r_usec, negative);
    if (rc != 0 || r_usec == NULL || s == NULL) {
        return rc;
    }
    uint64_t extra = read_extra_delay_usec();
    if (extra == 0) {
        return 0;
    }
    pa_get_direction_fn real_dir = __atomic_load_n(&g_real_get_direction, __ATOMIC_RELAXED);
    if (real_dir != NULL && real_dir(s) != PA_STREAM_PLAYBACK_DIR) {
        return 0;
    }
    int is_neg = (negative != NULL && *negative != 0);
    if (is_neg) {
        if (extra >= *r_usec) {
            *r_usec = extra - *r_usec;
            *negative = 0;
        } else {
            *r_usec = *r_usec - extra;
        }
    } else {
        *r_usec += extra;
    }
    return 0;
}
