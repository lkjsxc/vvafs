// trace [-k N] LOG COMMAND...: run COMMAND, append every write and fsync it completes to LOG.
// With -k N the command is killed as it enters its Nth write, before the kernel sees it.
// Log entry: tag (W write, S sync, A text on descriptor 2), path length, path, offset, length, bytes.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/user.h>
#include <sys/wait.h>
#include <unistd.h>
static void die(const char *what) { perror(what); exit(125); }
static uint64_t position(pid_t pid, int fd) {
    char path[64], line[128]; uint64_t at = 0;
    snprintf(path, sizeof path, "/proc/%d/fdinfo/%d", pid, fd);
    FILE *f = fopen(path, "r"); if (!f) die(path);
    while (fgets(line, sizeof line, f)) if (sscanf(line, "pos: %lu", &at) == 1) break;
    fclose(f); return at;
}
int main(int argc, char **argv) {
    long kill_at = 0; int arg = 1;
    if (argc > 2 && !strcmp(argv[1], "-k")) { kill_at = atol(argv[2]); arg = 3; }
    if (argc < arg + 2) return 125;
    FILE *log = fopen(argv[arg], "wb"); if (!log) die(argv[arg]);
    pid_t pid = fork(); if (pid < 0) die("fork");
    if (!pid) { ptrace(PTRACE_TRACEME, 0, 0, 0); raise(SIGSTOP); execv(argv[arg + 1], argv + arg + 1); die("exec"); }
    int status; waitpid(pid, &status, 0);
    ptrace(PTRACE_SETOPTIONS, pid, 0, PTRACE_O_TRACESYSGOOD | PTRACE_O_EXITKILL);
    int inside = 0, signal = 0; long writes = 0; uint64_t at = 0; struct user_regs_struct entry = {0};
    for (;;) {
        if (ptrace(PTRACE_SYSCALL, pid, 0, signal) < 0) die("ptrace");
        if (waitpid(pid, &status, 0) < 0) die("waitpid");
        signal = 0;
        if (WIFEXITED(status) || WIFSIGNALED(status)) break;
        if (WSTOPSIG(status) != (SIGTRAP | 0x80)) { if (WSTOPSIG(status) != SIGTRAP) signal = WSTOPSIG(status); continue; }
        struct user_regs_struct r; ptrace(PTRACE_GETREGS, pid, 0, &r);
        inside = !inside;
        if (inside) {
            entry = r;
            if (r.orig_rax == SYS_write) {
                char link[64], path[4096]; ssize_t n;
                snprintf(link, sizeof link, "/proc/%d/fd/%d", pid, (int)r.rdi);
                n = readlink(link, path, sizeof path);
                if (n > 0 && path[0] == '/' && (int)r.rdi != 2) at = position(pid, (int)r.rdi);
                if (kill_at && ++writes == kill_at) { kill(pid, SIGKILL); waitpid(pid, &status, 0); fclose(log); return 137; }
            }
            if (r.orig_rax == SYS_pwrite64 || r.orig_rax == SYS_writev || r.orig_rax == SYS_ftruncate || r.orig_rax == SYS_fallocate) {
                fprintf(stderr, "trace: unexpected syscall %lld\n", (long long)r.orig_rax); kill(pid, SIGKILL); return 125;
            }
            continue;
        }
        long result = (long)r.rax; char tag = 0; uint64_t length = 0, where = 0;
        if (entry.orig_rax == SYS_write && result > 0) { tag = 'W'; length = (uint64_t)result; where = at; }
        if ((entry.orig_rax == SYS_fsync || entry.orig_rax == SYS_fdatasync) && result == 0) tag = 'S';
        if (!tag) continue;
        char link[64], path[4096]; snprintf(link, sizeof link, "/proc/%d/fd/%d", pid, (int)entry.rdi);
        ssize_t n = readlink(link, path, sizeof path - 1); if (n < 0) die("readlink");
        uint32_t size = (uint32_t)n;
        fputc(tag, log); fwrite(&size, 4, 1, log); fwrite(path, 1, size, log); fwrite(&where, 8, 1, log); fwrite(&length, 8, 1, log);
        if (length) {
            char *copy = malloc(length); struct iovec here = {copy, length}, there = {(void *)entry.rsi, length};
            if (process_vm_readv(pid, &here, 1, &there, 1, 0) != (ssize_t)length) die("process_vm_readv");
            fwrite(copy, 1, length, log); free(copy);
        }
    }
    fclose(log);
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
