// Cost of reading and writing KSM-merged pages, local vs. remote NUMA node.
//
//   gcc -O2 -o numa_bench numa_bench.c && sudo ./numa_bench <MiB> <procs_per_node> <reps>
//
// <procs_per_node> processes run on each of the 2 nodes. Every process holds the SAME
// <MiB> of data (as identical sandboxes would), first-touched on its own node, 4 KiB pages.
// The data is one random pointer cycle over all its cache lines, so it can be read two ways:
//   chase  one dependent load per line -> latency (ns)
//   scan   sequential sum              -> bandwidth (GiB/s per process)
// States: private  KSM off, every process has its own local copy
//         across0  merged with merge_across_nodes=0 (one copy per node)
//         across1  merged with merge_across_nodes=1 (one copy for the machine)
// After merging ksmd is stopped (run=0 keeps pages merged), so only placement is measured.
// Each is measured "solo" (one process at a time) and "all" (all at once). Last, "write1":
// first write to each page (ns/page; merged pages must be copied back).
// One JSON line per process and measurement. "local" = share of its pages on its own node.
#define _GNU_SOURCE
#include <fcntl.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#define K "/sys/kernel/mm/ksm/"
#define LINE 64
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static void die(const char *m) { perror(m); exit(1); }
static void put(const char *f, long v) { char p[128]; snprintf(p, 128, K "%s", f); FILE *h = fopen(p, "w"); if (!h || fprintf(h, "%ld", v) < 0 || fclose(h)) die(f); }
static long get(const char *f) { char p[128]; long v; snprintf(p, 128, K "%s", f); FILE *h = fopen(p, "r"); if (!h || fscanf(h, "%ld", &v) != 1) die(f); fclose(h); return v; }
static unsigned long node1_pfn(void) {              // first pfn of node 1 (nodes are contiguous here)
    FILE *h = fopen("/proc/zoneinfo", "r"); char l[256]; int n = 0; unsigned long best = 0, v;
    while (fgets(l, 256, h)) { sscanf(l, "Node %d,", &n); if (n == 1 && sscanf(l, " start_pfn: %lu", &v) == 1 && v && (!best || v < best)) best = v; }
    fclose(h); return best; }
static double local_share(char *m, size_t sz, int node, unsigned long n1) {
    int fd = open("/proc/self/pagemap", O_RDONLY); size_t n = sz / 4096, loc = 0; uint64_t *e = malloc(n * 8);
    if (pread(fd, e, n * 8, (uintptr_t)m / 4096 * 8) != (ssize_t)(n * 8)) die("pagemap");
    for (size_t i = 0; i < n; i++) loc += ((e[i] & ((1ULL << 55) - 1)) >= n1) == node;
    close(fd); free(e); return (double)loc / n; }

struct shared { pthread_barrier_t b; int state, rep; };
static const char *ST[] = {"private", "across0", "across1"};

static void measure(struct shared *s, char *m, size_t sz, int id, int node, int np, unsigned long n1, int state, int rep) {
    size_t lines = sz / LINE, steps = lines < 2000000 ? 2000000 : lines > 6000000 ? 6000000 : lines;
    double loc = local_share(m, sz, node, n1);
    for (int mode = 0; mode < 2; mode++) {                              // solo, all
        for (int turn = 0; turn < (mode ? 1 : np); turn++) {
            pthread_barrier_wait(&s->b);
            if (!mode && turn != id) continue;
            // each process starts elsewhere, so sharing one copy does not turn into lockstep prefetching
            size_t off = sz / np * id / LINE * LINE; volatile uint64_t sink = 0; uint64_t i = off / LINE;
            for (size_t k = 0; k < (lines < steps ? lines : steps); k++) i = *(uint64_t *)(m + i * LINE);   // warm
            double t = now();
            for (size_t k = 0; k < steps; k++) i = *(uint64_t *)(m + i * LINE);
            double ns = (now() - t) * 1e9 / steps; sink += i;
            int passes = (int)((1UL << 30) / sz); if (passes < 2) passes = 2;
            if (mode) pthread_barrier_wait(&s->b);
            uint64_t sum = 0; t = now();
            for (int p = 0; p < passes; p++) for (int half = 0; half < 2; half++)
                for (uint64_t *q = (uint64_t *)(m + (half ? 0 : off)), *e = (uint64_t *)(m + (half ? off : sz)); q < e; q += 4) sum += q[0] + q[1] + q[2] + q[3];
            double gib = (double)sz * passes / (1UL << 30) / (now() - t); sink += sum;
            printf("{\"state\":\"%s\",\"mode\":\"%s\",\"rep\":%d,\"proc\":%d,\"node\":%d,\"procs_per_node\":%d,\"MiB\":%zu,\"local\":%.3f,\"chase_ns\":%.2f,\"scan_GiBs\":%.3f}\n",
                   ST[state], mode ? "all" : "solo", rep, id, node, np / 2, sz >> 20, loc, ns, gib);
            fflush(stdout);
        }
        pthread_barrier_wait(&s->b);
    }
    for (int turn = 0; turn < np; turn++) {                             // write1, one process at a time
        pthread_barrier_wait(&s->b);
        if (turn != id) continue;
        double t = now();
        for (size_t o = 0; o < sz; o += 4096) *(volatile uint64_t *)(m + o + 8) = 1;
        double ns = (now() - t) * 1e9 / (sz / 4096);
        for (size_t o = 0; o < sz; o += 4096) *(volatile uint64_t *)(m + o + 8) = 0;      // restore
        printf("{\"state\":\"%s\",\"mode\":\"write1\",\"rep\":%d,\"proc\":%d,\"node\":%d,\"procs_per_node\":%d,\"MiB\":%zu,\"local\":%.3f,\"write_ns_per_page\":%.1f}\n",
               ST[state], rep, id, node, np / 2, sz >> 20, loc, ns); fflush(stdout);
    }
    pthread_barrier_wait(&s->b);
}

int main(int c, char **v) {
    if (c < 4) { fprintf(stderr, "usage: %s MiB procs_per_node reps\n", v[0]); return 1; }
    size_t sz = atol(v[1]) << 20, lines = sz / LINE; int np = atoi(v[2]) * 2, reps = atoi(v[3]);
    unsigned long n1 = node1_pfn();
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct shared *s = mmap(0, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    pthread_barrierattr_t a; pthread_barrierattr_init(&a); pthread_barrierattr_setpshared(&a, PTHREAD_PROCESS_SHARED);
    pthread_barrier_init(&s->b, &a, np + 1);
    uint32_t *perm = malloc(lines * 4); srand48(1);                     // Sattolo: one cycle over all lines
    for (size_t i = 0; i < lines; i++) perm[i] = i;
    for (size_t i = lines - 1; i > 0; i--) { size_t j = lrand48() % i; uint32_t t = perm[i]; perm[i] = perm[j]; perm[j] = t; }
    put("run", 2); put("run", 0);
    put("pages_to_scan", 50000); put("sleep_millisecs", 0); put("smart_scan", 0); put("max_page_sharing", 256); put("use_zero_pages", 0);
    for (int id = 0; id < np; id++) if (!fork()) {
        int node = id % 2, cpu = node + 2 * (id / 2);                   // this machine: even cpus = node 0; 0-27 = first threads
        cpu_set_t cs; CPU_ZERO(&cs); CPU_SET(cpu, &cs); if (sched_setaffinity(0, sizeof cs, &cs)) die("affinity");
        char *m = mmap(0, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (m == MAP_FAILED) die("mmap");
        madvise(m, sz, MADV_NOHUGEPAGE);
        for (size_t i = 0; i < lines; i++) { uint64_t *l = (uint64_t *)(m + i * LINE); l[0] = perm[i]; for (int k = 1; k < 8; k++) l[k] = 0; }
        if (madvise(m, sz, MADV_MERGEABLE)) die("MERGEABLE");
        pthread_barrier_wait(&s->b);
        for (;;) { pthread_barrier_wait(&s->b); if (s->state < 0) _exit(0); measure(s, m, sz, id, node, np, n1, s->state, s->rep); }
    }
    pthread_barrier_wait(&s->b);
    long pages = sz / 4096;
    for (int rep = 0; rep < reps; rep++) for (int k = 0; k < 3; k++) {
        int st = (k + rep) % 3;                                         // rotate the order
        put("run", 2); put("run", 0);
        if (st) {
            put("merge_across_nodes", st == 2); long want = pages * (np - (st == 2 ? 1 : 2)); put("run", 1);
            double t = now(); while (get("pages_sharing") < want && now() - t < 120) usleep(50000);
            fprintf(stderr, "%s: merged %.1f%% of expected in %.1fs\n", ST[st], want ? 100.0 * get("pages_sharing") / want : 100.0, now() - t);
            put("run", 0);
        }
        s->state = st; s->rep = rep; pthread_barrier_wait(&s->b);
        int waits = (np + 1) + (1 + 1 + 1) + (np + 1);                           // must mirror measure()
        for (int i = 0; i < waits; i++) pthread_barrier_wait(&s->b);
    }
    s->state = -1; pthread_barrier_wait(&s->b);
    while (wait(NULL) > 0) {}
    put("run", 2); put("run", 0); put("merge_across_nodes", 1);
    return 0;
}
