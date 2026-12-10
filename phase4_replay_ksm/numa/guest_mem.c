// Runs INSIDE a sandbox: how fast can the guest read a file that lives in its RAM (tmpfs)?
//   guest_mem make <file> <MiB>   write content that is the same in every sandbox, each page different
//   guest_mem read <file>         dependent random reads (ns each) and sequential reads (GiB/s)
// Built static (musl) by numa_frozen.py and copied into the guest.
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
int main(int c, char **v) {
    if (c == 4 && !strcmp(v[1], "make")) {
        FILE *f = fopen(v[2], "w"); uint64_t x = 88172645463325252ULL, buf[512];
        for (long p = 0; p < atol(v[3]) * 256; p++) {
            for (int i = 0; i < 512; i++) { x ^= x << 13; x ^= x >> 7; x ^= x << 17; buf[i] = i % 8 ? x : 0; }   // first word of each line = 0
            if (fwrite(buf, 4096, 1, f) != 1) { perror("write"); return 1; }
        }
        return fclose(f) ? 1 : 0;
    }
    int fd = open(v[2], O_RDONLY); struct stat st; if (c < 3 || fd < 0 || fstat(fd, &st)) { perror("open"); return 1; }
    uint64_t lines = st.st_size / 64, sum = 0, i = 0;                         // a power of two
    char *m = mmap(0, st.st_size, PROT_READ, MAP_SHARED, fd, 0); if (m == MAP_FAILED) { perror("mmap"); return 1; }
    for (long o = 0; o < st.st_size; o += 4096) sum += m[o];                   // map (and re-fault after merging) first
    double t = now(); long steps = 1500000;
    for (long k = 0; k < steps; k++) i = (i * 1664525 + 1013904223 + *(volatile uint64_t *)(m + i * 64)) & (lines - 1);   // +0, but the CPU must wait for it
    double ns = (now() - t) * 1e9 / steps; sum += i;
    int passes = 8; t = now();
    for (int p = 0; p < passes; p++) for (uint64_t *q = (uint64_t *)m, *e = (uint64_t *)(m + st.st_size); q < e; q += 4) sum += q[0] + q[1] + q[2] + q[3];
    double g = (double)st.st_size * passes / (1UL << 30) / (now() - t);
    printf("{\"chase_ns\": %.2f, \"scan_GiBs\": %.3f, \"sum\": %lu}\n", ns, g, (unsigned long)(sum & 1023));
    return 0;
}
