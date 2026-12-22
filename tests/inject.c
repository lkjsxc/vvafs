// inject CALL SUFFIX N COMMAND...: the Nth fsync, read or write that COMMAND makes on a file whose
// path ends in SUFFIX fails with EIO and does nothing.
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/syscall.h>
#include <sys/user.h>
#include <sys/wait.h>
#include <unistd.h>

static int matches(pid_t child, int fd, const char *suffix) {
  char link[64], path[4096];
  snprintf(link, sizeof link, "/proc/%d/fd/%d", child, fd);
  ssize_t n = readlink(link, path, sizeof path);
  size_t want = strlen(suffix);
  return n >= (ssize_t)want && !memcmp(path + n - want, suffix, want);
}

int main(int argc, char **argv) {
  if (argc < 5) return 125;
  long call = !strcmp(argv[1], "fsync") ? SYS_fsync : !strcmp(argv[1], "write") ? SYS_write : SYS_read;
  long left = atol(argv[3]);
  pid_t child = fork();
  if (!child) { ptrace(PTRACE_TRACEME, 0, 0, 0); raise(SIGSTOP); execv(argv[4], argv + 4); _exit(125); }
  int status, inside = 0, hit = 0, deliver = 0;
  waitpid(child, &status, 0);
  ptrace(PTRACE_SETOPTIONS, child, 0, PTRACE_O_TRACESYSGOOD | PTRACE_O_EXITKILL);
  for (;;) {
    ptrace(PTRACE_SYSCALL, child, 0, deliver);
    waitpid(child, &status, 0);
    deliver = 0;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128;
    if (WSTOPSIG(status) != (SIGTRAP | 0x80)) {
      if (WSTOPSIG(status) != SIGTRAP) deliver = WSTOPSIG(status);
      continue;
    }
    struct user_regs_struct r;
    ptrace(PTRACE_GETREGS, child, 0, &r);
    inside = !inside;
    if (inside && (long)r.orig_rax == call && matches(child, r.rdi, argv[2]) && --left == 0) {
      fprintf(stderr, "injected\n");
      r.orig_rax = -1; hit = 1;
      ptrace(PTRACE_SETREGS, child, 0, &r);
    } else if (!inside && hit) {
      r.rax = -5; hit = 0;
      ptrace(PTRACE_SETREGS, child, 0, &r);
    }
  }
}
