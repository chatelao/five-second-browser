#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <limits.h>
#include <linux/input.h>
#include <linux/watchdog.h>
#include <net/if.h>
#include <poll.h>
#include <pthread.h>
#include <pwd.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <stdarg.h>
#include <time.h>

#ifndef IOPRIO_WHO_PROCESS
#define IOPRIO_WHO_PROCESS 1
#endif
#ifndef IOPRIO_CLASS_IDLE
#define IOPRIO_CLASS_IDLE 3
#endif
#ifndef IOPRIO_PRIO_VALUE
#define IOPRIO_PRIO_VALUE(class, data) (((class) << 13) | (data))
#endif

static void set_idle_ioprio(void) {
#ifdef SYS_ioprio_set
    (void)syscall(SYS_ioprio_set, IOPRIO_WHO_PROCESS, 0,
                  IOPRIO_PRIO_VALUE(IOPRIO_CLASS_IDLE, 0));
#endif
}

static long elapsed_ms_since(const struct timespec *start) {
    struct timespec now = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &now);
    long ms = (now.tv_sec - start->tv_sec) * 1000L +
              (now.tv_nsec - start->tv_nsec) / 1000000L;
    return ms < 0 ? 0 : ms;
}

static volatile sig_atomic_t g_shutdown_requested = 0;
static char g_init_log_path[PATH_MAX + 64] = "";
static struct timespec g_boot_ts = {0, 0};

static void on_signal(int sig) {
    (void)sig;
    g_shutdown_requested = 1;
}

static void log_boot(const char *fmt, ...) {
    char msg[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);

    fprintf(stderr, "%s\n", msg);
    fflush(stderr);

    int kfd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (kfd >= 0) {
        dprintf(kfd, "<6>%s\n", msg);
        close(kfd);
    }

    if (g_init_log_path[0] != '\0') {
        struct timespec now = {0, 0};
        clock_gettime(CLOCK_MONOTONIC, &now);
        long ms = (now.tv_sec - g_boot_ts.tv_sec) * 1000L +
                  (now.tv_nsec - g_boot_ts.tv_nsec) / 1000000L;
        if (ms < 0) ms = 0;
        int lfd = open(g_init_log_path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
        if (lfd >= 0) {
            dprintf(lfd, "[+%ld.%03lds] [init] %s\n", ms / 1000L, ms % 1000L, msg);
            close(lfd);
        }
    }
}

static void pin_cpus(int cpu_a, int cpu_b) {
    if (cpu_a < 0 || cpu_b < 0) return;
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu_a, &set);
    CPU_SET(cpu_b, &set);
    if (sched_setaffinity(0, sizeof(set), &set) != 0) {
        /* Fallback for CI runners with fewer than 4 logical CPUs */
        CPU_ZERO(&set);
        CPU_SET(0, &set);
        (void)sched_setaffinity(0, sizeof(set), &set);
    }
}

static void resolve_bin_dir(const char *argv0, char *out, size_t out_len) {
    const char *env_bin = getenv("BIN_DIR");
    if (env_bin && env_bin[0] != '\0') {
        snprintf(out, out_len, "%s", env_bin);
        return;
    }
    char exe_buf[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe_buf, sizeof(exe_buf) - 1);
    if (n > 0) {
        exe_buf[n] = '\0';
        char *dir = dirname(exe_buf);
        snprintf(out, out_len, "%s", dir);
        return;
    }
    char arg_buf[PATH_MAX];
    snprintf(arg_buf, sizeof(arg_buf), "%s", argv0);
    snprintf(out, out_len, "%s", dirname(arg_buf));
}

static int run_sync_cmd(const char *path, char *const argv[]) {
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        execv(path, argv);
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static pid_t spawn_pinned_prio(int cpu_a, int cpu_b, int niceness, int idle_io, const char *path, char *const argv[]) {
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        (void)setpgid(0, 0);
        pin_cpus(cpu_a, cpu_b);
        if (idle_io) {
            set_idle_ioprio();
        }
        if (niceness != 0) {
            errno = 0;
            if (nice(niceness) == -1 && errno != 0) {
                /* Best-effort priority adjustment */
            }
        }
        execv(path, argv);
        log_boot("5s-init: execv(%s) failed: %s", path, strerror(errno));
        _exit(127);
    }
    return pid;
}

static pid_t spawn_pinned(int cpu_a, int cpu_b, int niceness, const char *path, char *const argv[]) {
    return spawn_pinned_prio(cpu_a, cpu_b, niceness, 0, path, argv);
}

static int is_submount(const char *path, const char *parent) {
    struct stat st_path, st_parent;
    if (stat(path, &st_path) != 0 || stat(parent, &st_parent) != 0) {
        return 0;
    }
    return st_path.st_dev != st_parent.st_dev;
}

static void bring_up_loopback(void) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return;
    struct ifreq ifr;
    memset(&ifr, 0, sizeof(ifr));
    snprintf(ifr.ifr_name, sizeof(ifr.ifr_name), "lo");
    if (ioctl(fd, SIOCGIFFLAGS, &ifr) == 0) {
        ifr.ifr_flags |= IFF_UP;
        (void)ioctl(fd, SIOCSIFFLAGS, &ifr);
    }
    close(fd);
}

static void attach_tty1_console(void) {
    int fd = open("/dev/tty1", O_RDWR | O_NOCTTY);
    if (fd < 0) {
        fd = open("/dev/console", O_RDWR | O_NOCTTY);
    }
    if (fd >= 0) {
        (void)setsid();
        (void)ioctl(fd, TIOCSCTTY, 1);
        (void)dup2(fd, STDIN_FILENO);
        (void)dup2(fd, STDOUT_FILENO);
        (void)dup2(fd, STDERR_FILENO);
        if (fd > STDERR_FILENO) {
            close(fd);
        }
    }
}

static void fix_drm_permissions(void) {
    DIR *dir = opendir("/dev/dri");
    if (!dir) return;
    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL) {
        if (strncmp(ent->d_name, "renderD", 7) != 0) continue;
        char path[PATH_MAX];
        snprintf(path, sizeof(path), "/dev/dri/%s", ent->d_name);
        (void)chmod(path, 0666);
    }
    closedir(dir);
}

static void start_system_dbus_early(void) {
    if (access("/run/dbus/system_bus_socket", F_OK) == 0) return;
    if (access("/usr/bin/dbus-daemon", X_OK) != 0) return;
    /* dbus-uuidgen/dbus-daemon can block on getrandom() until the CRNG is
     * ready (~1.7s on the HP Pavilion); never stall PID 1 on them. */
    pid_t pid = fork();
    if (pid != 0) return;
    (void)setsid();
    if ((access("/etc/machine-id", F_OK) != 0 || access("/var/lib/dbus/machine-id", F_OK) != 0) &&
        access("/usr/bin/dbus-uuidgen", X_OK) == 0) {
        char *uuid_argv[] = {"/usr/bin/dbus-uuidgen", "--ensure", NULL};
        (void)run_sync_cmd("/usr/bin/dbus-uuidgen", uuid_argv);
    }
    char *dbus_argv[] = {"/usr/bin/dbus-daemon", "--system", "--fork", "--nopidfile", NULL};
    (void)run_sync_cmd("/usr/bin/dbus-daemon", dbus_argv);
    _exit(0);
}

/* Load GPU and Wi-Fi modules right away instead of waiting for udev/launch.sh. */
static void spawn_early_modprobe_async(void) {
    if (access("/sbin/modprobe", X_OK) != 0 && access("/usr/sbin/modprobe", X_OK) != 0) return;
    const char *mp = access("/sbin/modprobe", X_OK) == 0 ? "/sbin/modprobe" : "/usr/sbin/modprobe";
    static const char *const mods[] = {"i915", "iwlwifi", NULL};
    for (size_t i = 0; mods[i] != NULL; i++) {
        pid_t pid = fork();
        if (pid != 0) continue;
        (void)setsid();
        char *argv[] = {(char *)mp, "-q", (char *)mods[i], NULL};
        execv(mp, argv);
        _exit(127);
    }
}

static int is_fast_internal_root(void) {
    FILE *f = fopen("/proc/mounts", "r");
    if (!f) return 0;
    char line[1024];
    char dev[256] = {0}, fstype[128] = {0};
    int found = 0;
    while (fgets(line, sizeof(line), f)) {
        char *saveptr = NULL;
        char *tok_dev = strtok_r(line, " \t", &saveptr);
        char *tok_mnt = strtok_r(NULL, " \t", &saveptr);
        char *tok_fs = strtok_r(NULL, " \t", &saveptr);
        if (tok_dev && tok_mnt && tok_fs && strcmp(tok_mnt, "/") == 0) {
            snprintf(dev, sizeof(dev), "%s", tok_dev);
            snprintf(fstype, sizeof(fstype), "%s", tok_fs);
            found = 1;
            break;
        }
    }
    fclose(f);
    if (!found) return 0;
    if (strcmp(fstype, "overlay") == 0 || strcmp(fstype, "squashfs") == 0 ||
        strcmp(fstype, "rootfs") == 0 || strcmp(fstype, "tmpfs") == 0) {
        return 0;
    }
    struct stat st_root;
    if (stat("/", &st_root) == 0) {
        char sys_rem[PATH_MAX];
        unsigned int maj = major(st_root.st_dev);
        unsigned int min = minor(st_root.st_dev);
        snprintf(sys_rem, sizeof(sys_rem), "/sys/dev/block/%u:%u/../removable", maj, min);
        int rfd = open(sys_rem, O_RDONLY | O_CLOEXEC);
        if (rfd < 0) {
            snprintf(sys_rem, sizeof(sys_rem), "/sys/dev/block/%u:%u/removable", maj, min);
            rfd = open(sys_rem, O_RDONLY | O_CLOEXEC);
        }
        if (rfd >= 0) {
            char ch = '\0';
            ssize_t n = read(rfd, &ch, 1);
            close(rfd);
            return (n == 1 && ch == '0');
        }
    }

    if (strncmp(dev, "/dev/", 5) != 0) return 0;

    const char *bname = dev + 5;
    char rem_path[PATH_MAX];
    snprintf(rem_path, sizeof(rem_path), "/sys/class/block/%s/../removable", bname);
    int fd = open(rem_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        snprintf(rem_path, sizeof(rem_path), "/sys/class/block/%s/removable", bname);
        fd = open(rem_path, O_RDONLY | O_CLOEXEC);
    }
    if (fd < 0) return 0;
    char ch = '\0';
    ssize_t n = read(fd, &ch, 1);
    close(fd);
    return (n == 1 && ch == '0');
}

static void setup_pid1_mounts(void) {
    setenv("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", 0);
    mkdir("/proc", 0755);
    mkdir("/sys", 0755);
    mkdir("/dev", 0755);
    mkdir("/run", 0755);
    if (!is_submount("/proc", "/")) (void)mount("proc", "/proc", "proc", 0, NULL);
    if (!is_submount("/sys", "/")) (void)mount("sysfs", "/sys", "sysfs", 0, NULL);
    if (!is_submount("/dev", "/")) (void)mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    mkdir("/dev/pts", 0755);
    mkdir("/dev/shm", 01777);
    if (!is_submount("/dev/pts", "/dev")) (void)mount("devpts", "/dev/pts", "devpts", 0, NULL);
    if (!is_submount("/dev/shm", "/dev")) (void)mount("tmpfs", "/dev/shm", "tmpfs", 0, "mode=1777");
    mkdir("/tmp", 01777);
    if (access("/tmp/fb0", F_OK) != 0 && !is_submount("/tmp", "/")) {
        (void)mount("tmpfs", "/tmp", "tmpfs", 0, "mode=1777");
    }
    (void)chmod("/tmp", 01777);
    if (!is_submount("/run", "/")) (void)mount("tmpfs", "/run", "tmpfs", 0, "mode=0755");
    if (access("/sys/firmware/efi", F_OK) == 0) {
        (void)mount("efivarfs", "/sys/firmware/efi/efivars", "efivarfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL);
    }
    (void)mount(NULL, "/", NULL, MS_REMOUNT | MS_NOATIME, NULL);
    {
        char hbuf[128] = "5s-browser";
        int hfd = open("/etc/hostname", O_RDONLY | O_CLOEXEC);
        if (hfd >= 0) {
            ssize_t hn = read(hfd, hbuf, sizeof(hbuf) - 1);
            close(hfd);
            if (hn > 0) {
                hbuf[hn] = '\0';
                for (ssize_t k = 0; k < hn; k++) {
                    if (hbuf[k] == '\n' || hbuf[k] == '\r' || hbuf[k] == ' ') {
                        hbuf[k] = '\0';
                        break;
                    }
                }
            }
        }
        if (hbuf[0] != '\0') {
            if (sethostname(hbuf, strlen(hbuf)) != 0) {
                /* Best-effort hostname setup */
            }
        }
    }
    attach_tty1_console();
    bring_up_loopback();
    fix_drm_permissions();

    mkdir("/run/dbus", 0755);
    mkdir("/var/lib/dbus", 0755);
    start_system_dbus_early();
    spawn_early_modprobe_async();
}

static pid_t spawn_udevd_early_async(void) {
    if (access("/lib/systemd/systemd-udevd", X_OK) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        (void)setpgid(0, 0);
        pin_cpus(1, 3);
        errno = 0;
        if (nice(5) == -1 && errno != 0) {
            /* Best-effort priority adjustment */
        }
        char *udevd_argv[] = {"/lib/systemd/systemd-udevd", "--daemon", NULL};
        (void)run_sync_cmd("/lib/systemd/systemd-udevd", udevd_argv);
        if (access("/usr/bin/udevadm", X_OK) == 0) {
            char *trig_fast_argv[] = {
                "/usr/bin/udevadm", "trigger", "--type=devices", "--action=add",
                "--subsystem-match=drm", "--subsystem-match=input",
                "--subsystem-match=block", NULL
            };
            (void)run_sync_cmd("/usr/bin/udevadm", trig_fast_argv);
        }
        _exit(0);
    }
    return pid;
}

static pid_t spawn_ssd_readahead_async(void) {
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        (void)setpgid(0, 0);
        pin_cpus(1, 3);
        set_idle_ioprio();
        errno = 0;
        if (nice(10) == -1 && errno != 0) {
            /* Best-effort priority adjustment */
        }
        static const char *const files[] = {
            "/usr/bin/cage",
            "/usr/lib/x86_64-linux-gnu/dri/i965_drv_video.so",
            "/usr/lib/x86_64-linux-gnu/dri/i965_dri.so",
            "/usr/lib/chromium/chromium",
            "/usr/lib/chromium/libEGL.so",
            "/usr/lib/chromium/libGLESv2.so",
            "/usr/lib/chromium/icudtl.dat",
            "/usr/lib/chromium/v8_context_snapshot.bin",
            "/usr/lib/chromium/resources.pak",
            "/usr/lib/chromium/chrome_100_percent.pak",
            "/usr/lib/chromium/chrome_200_percent.pak",
            "/usr/lib/chromium/locales/en-US.pak",
            "/usr/lib/chromium/libffmpeg.so",
            NULL
        };
        for (size_t i = 0; files[i] != NULL; i++) {
            int fd = open(files[i], O_RDONLY | O_CLOEXEC);
            if (fd < 0) continue;
            struct stat st;
            if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size > 0) {
                (void)readahead(fd, 0, (size_t)st.st_size);
            }
            close(fd);
        }
        _exit(0);
    }
    return pid;
}

static pid_t spawn_udev_trigger_async(void) {
    if (access("/usr/bin/udevadm", X_OK) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        (void)setpgid(0, 0);
        pin_cpus(1, 3);
        set_idle_ioprio();
        errno = 0;
        if (nice(10) == -1 && errno != 0) {
            /* Best-effort priority adjustment */
        }
        char *trig_sub_argv[] = {"/usr/bin/udevadm", "trigger", "--type=subsystems", "--action=add", "--subsystem-nomatch=drm", NULL};
        char *trig_dev_argv[] = {"/usr/bin/udevadm", "trigger", "--type=devices", "--action=add", "--subsystem-nomatch=drm", NULL};
        (void)run_sync_cmd("/usr/bin/udevadm", trig_sub_argv);
        (void)run_sync_cmd("/usr/bin/udevadm", trig_dev_argv);
        _exit(0);
    }
    return pid;
}

static pid_t spawn_debug_tty2(void) {
    if (access("/dev/tty2", R_OK | W_OK) != 0 || access("/bin/bash", X_OK) != 0) {
        return -1;
    }
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        int fd = open("/dev/tty2", O_RDWR | O_NOCTTY);
        if (fd >= 0) {
            (void)setsid();
            (void)ioctl(fd, TIOCSCTTY, 1);
            (void)dup2(fd, STDIN_FILENO);
            (void)dup2(fd, STDOUT_FILENO);
            (void)dup2(fd, STDERR_FILENO);
            if (fd > STDERR_FILENO) close(fd);
        }
        setenv("TERM", "linux", 1);
        char *sh_argv[] = {"/bin/bash", "-i", NULL};
        execv("/bin/bash", sh_argv);
        _exit(127);
    }
    return pid;
}

static int file_contains_ci(const char *path, const char *needle) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char buf[4096];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = '\0';
    return strcasestr(buf, needle) != NULL;
}

static int is_debug_tty_enabled(const char *state_dir) {
    if (file_contains_ci("/proc/cmdline", "5s.debug=1")) return 1;
    char path[PATH_MAX + 32];
    snprintf(path, sizeof(path), "%.4000s/wifi.txt", state_dir);
    if (file_contains_ci(path, "DEBUG_TTY=true") || file_contains_ci(path, "DEBUG_TTY=1")) return 1;
    if (file_contains_ci("/boot/efi/wifi.txt", "DEBUG_TTY=true") ||
        file_contains_ci("/boot/efi/wifi.txt", "DEBUG_TTY=1")) return 1;
    return 0;
}

static int open_hardware_watchdog(void) {
    int fd = open("/dev/watchdog", O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    int timeout = 60;
    (void)ioctl(fd, WDIOC_SETTIMEOUT, &timeout);
    (void)ioctl(fd, WDIOC_KEEPALIVE, 0);
    return fd;
}

static int read_int_file(const char *path, int *out) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char buf[64];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return -1;
    buf[n] = '\0';
    int i = 0;
    while (buf[i] == ' ' || buf[i] == '\t' || buf[i] == '\n' || buf[i] == '\r') i++;
    if (buf[i] < '0' || buf[i] > '9') return -1;
    int val = 0;
    while (buf[i] >= '0' && buf[i] <= '9') {
        val = val * 10 + (buf[i] - '0');
        i++;
    }
    *out = val;
    return 0;
}

static int check_battery_critical(void) {
    DIR *dir = opendir("/sys/class/power_supply");
    if (!dir) return 0;
    struct dirent *ent;
    int critical = 0;
    while ((ent = readdir(dir)) != NULL) {
        if (strncmp(ent->d_name, "BAT", 3) != 0) continue;
        char status_path[PATH_MAX];
        char cap_path[PATH_MAX];
        snprintf(status_path, sizeof(status_path), "/sys/class/power_supply/%s/status", ent->d_name);
        snprintf(cap_path, sizeof(cap_path), "/sys/class/power_supply/%s/capacity", ent->d_name);
        if (!file_contains_ci(status_path, "Discharging")) continue;
        int cap = 100;
        if (read_int_file(cap_path, &cap) == 0 && cap <= 5) {
            critical = 1;
            break;
        }
    }
    closedir(dir);
    return critical;
}

#define BIT_WORD(nr) ((nr) / (sizeof(unsigned long) * 8))
#define BIT_MASK(nr) (1UL << ((nr) % (sizeof(unsigned long) * 8)))

static int has_power_key(int fd) {
    unsigned long evbits[2] = {0};
    unsigned long keybits[(KEY_MAX / (sizeof(unsigned long) * 8)) + 1] = {0};
    if (ioctl(fd, EVIOCGBIT(0, sizeof(evbits)), evbits) < 0) return 0;
    if (!(evbits[BIT_WORD(EV_KEY)] & BIT_MASK(EV_KEY))) return 0;
    if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(keybits)), keybits) < 0) return 0;
    return (keybits[BIT_WORD(KEY_POWER)] & BIT_MASK(KEY_POWER)) != 0;
}

static void scan_power_buttons(struct pollfd *fds, dev_t *rdevs, nfds_t *nfds, nfds_t max_fds) {
    if (*nfds >= max_fds) return;
    DIR *dir = opendir("/dev/input");
    if (!dir) return;
    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL && *nfds < max_fds) {
        if (strncmp(ent->d_name, "event", 5) != 0) continue;
        char path[PATH_MAX];
        snprintf(path, sizeof(path), "/dev/input/%s", ent->d_name);
        struct stat st;
        if (stat(path, &st) != 0) continue;
        int already_open = 0;
        for (nfds_t i = 0; i < *nfds; i++) {
            if (rdevs[i] == st.st_rdev) {
                already_open = 1;
                break;
            }
        }
        if (already_open) continue;
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd >= 0) {
            if (has_power_key(fd)) {
                fds[*nfds].fd = fd;
                fds[*nfds].events = POLLIN;
                fds[*nfds].revents = 0;
                rdevs[*nfds] = st.st_rdev;
                (*nfds)++;
            } else {
                close(fd);
            }
        }
    }
    closedir(dir);
}

static void *power_button_thread(void *arg) {
    (void)arg;
    struct pollfd fds[16];
    dev_t rdevs[16];
    nfds_t nfds = 0;
    struct timespec last_scan = {0, 0};

    while (!g_shutdown_requested) {
        struct timespec now = {0, 0};
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (last_scan.tv_sec == 0 || (now.tv_sec - last_scan.tv_sec) >= 2) {
            scan_power_buttons(fds, rdevs, &nfds, 16);
            last_scan = now;
        }
        if (nfds == 0) {
            usleep(500000);
            continue;
        }
        int rc = poll(fds, nfds, 1000);
        if (rc > 0) {
            for (nfds_t i = 0; i < nfds; ) {
                if (fds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                    close(fds[i].fd);
                    nfds--;
                    if (i < nfds) {
                        fds[i] = fds[nfds];
                        rdevs[i] = rdevs[nfds];
                    }
                    continue;
                }
                if (fds[i].revents & POLLIN) {
                    struct input_event ev;
                    while (read(fds[i].fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                        if (ev.type == EV_KEY && ev.code == KEY_POWER && ev.value == 1) {
                            log_boot("5s-init: KEY_POWER pressed, initiating clean shutdown");
                            g_shutdown_requested = 1;
                        }
                    }
                }
                i++;
            }
        }
    }
    for (nfds_t i = 0; i < nfds; i++) close(fds[i].fd);
    return NULL;
}

int main(int argc, char **argv) {
    const char *state_dir = getenv("STATE_DIR");
    if (!state_dir || state_dir[0] == '\0') {
        state_dir = "/var/cache/5s";
    }
    int test_mode = 0;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--state-dir") == 0 && i + 1 < argc) {
            state_dir = argv[++i];
        } else if (strcmp(argv[i], "--test-mode") == 0) {
            test_mode = 1;
        }
    }

    char bin_dir[PATH_MAX];
    resolve_bin_dir(argv[0], bin_dir, sizeof(bin_dir));

    clock_gettime(CLOCK_MONOTONIC, &g_boot_ts);

    if (getpid() == 1 && !test_mode) {
        setup_pid1_mounts();
    }

    struct timespec t_after_mounts = {0, 0};
    clock_gettime(CLOCK_MONOTONIC, &t_after_mounts);
    long pre_init_ms = g_boot_ts.tv_sec * 1000L + g_boot_ts.tv_nsec / 1000000L;
    long mounts_ms = (t_after_mounts.tv_sec - g_boot_ts.tv_sec) * 1000L +
                     (t_after_mounts.tv_nsec - g_boot_ts.tv_nsec) / 1000000L;
    if (mounts_ms < 0) mounts_ms = 0;

    if (!test_mode) {
        char logs_dir[PATH_MAX + 32];
        char cache_dir[PATH_MAX + 32];
        mkdir(state_dir, 0755);
        snprintf(logs_dir, sizeof(logs_dir), "%.4000s/logs", state_dir);
        snprintf(cache_dir, sizeof(cache_dir), "%.4000s/chromium_cache", state_dir);
        mkdir(logs_dir, 0755);
        mkdir(cache_dir, 0755);
        if (getpid() == 1) {
            if (!is_submount(logs_dir, state_dir)) {
                (void)mount("tmpfs", logs_dir, "tmpfs", 0, "size=64M,mode=0755");
            }
            if (!is_submount(cache_dir, state_dir)) {
                char cache_opts[128] = "size=256M,mode=0755";
                struct passwd *pw = getpwnam("kiosk");
                if (pw != NULL) {
                    snprintf(cache_opts, sizeof(cache_opts),
                             "size=256M,mode=0755,uid=%u,gid=%u",
                             (unsigned)pw->pw_uid, (unsigned)pw->pw_gid);
                }
                (void)mount("tmpfs", cache_dir, "tmpfs", 0, cache_opts);
            }
        }
        snprintf(g_init_log_path, sizeof(g_init_log_path), "%.4000s/logs/init.log", state_dir);
        log_boot("5s-init: starting (pid=%d, pre_init=%ld.%03lds, mounts=%ldms, state_dir=%s, bin_dir=%s)",
                 (int)getpid(), pre_init_ms / 1000L, pre_init_ms % 1000L, mounts_ms, state_dir, bin_dir);

        int mfd = open("/run/5s-boot-marks", O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
        if (mfd >= 0) {
            dprintf(mfd, "5s_init_entry_ms=%ld\n5s_init_mounts_ms=%ld\n", pre_init_ms, mounts_ms);
            close(mfd);
        }
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGUSR1, &sa, NULL);

    /* Step 1: Immediate Visual Restore (t = 0 ms) */
    char splash_bin[PATH_MAX + 64];
    char frame_path[PATH_MAX + 128];
    char active_prof_path[PATH_MAX + 64];
    snprintf(splash_bin, sizeof(splash_bin), "%.4000s/5s-fb-splash", bin_dir);
    snprintf(active_prof_path, sizeof(active_prof_path), "%.4000s/active_profile", state_dir);
    frame_path[0] = '\0';
    {
        int apfd = open(active_prof_path, O_RDONLY | O_CLOEXEC);
        if (apfd >= 0) {
            char prof_id[64] = {0};
            ssize_t pn = read(apfd, prof_id, sizeof(prof_id) - 1);
            close(apfd);
            if (pn > 0) {
                for (ssize_t k = 0; k < pn; k++) {
                    if (prof_id[k] == '\n' || prof_id[k] == '\r' || prof_id[k] == ' ') {
                        prof_id[k] = '\0';
                        break;
                    }
                }
                if (prof_id[0] != '\0') {
                    char cand[PATH_MAX + 128];
                    snprintf(cand, sizeof(cand), "%.4000s/last_frame_%.63s.fb", state_dir, prof_id);
                    if (access(cand, R_OK) == 0) {
                        snprintf(frame_path, sizeof(frame_path), "%.4200s", cand);
                    }
                }
            }
        }
    }
    if (frame_path[0] == '\0') {
        snprintf(frame_path, sizeof(frame_path), "%.4000s/last_frame.fb", state_dir);
    }

    if (access(frame_path, R_OK) == 0 && access(splash_bin, X_OK) == 0) {
        char *splash_argv[] = {splash_bin, "--restore", frame_path, NULL};
        if (getpid() == 1 && !test_mode && getenv("FB_DEVICE") == NULL) {
            (void)spawn_pinned(0, 2, -5, splash_bin, splash_argv);
        } else {
            (void)run_sync_cmd(splash_bin, splash_argv);
        }
    }

    /* Step 2: Prepare Track B binaries (CPUs 1, 3) */
    char proxy_bin[PATH_MAX + 64];
    char net_bin[PATH_MAX + 64];
    char zram_bin[PATH_MAX + 64];
    char usb_log_bin[PATH_MAX + 64];
    char audio_bin[PATH_MAX + 64];
    char optical_bin[PATH_MAX + 64];
    char bt_bin[PATH_MAX + 64];
    snprintf(proxy_bin, sizeof(proxy_bin), "%s/cache_proxy.py", bin_dir);
    snprintf(net_bin, sizeof(net_bin), "%s/5s-net-fast.sh", bin_dir);
    snprintf(zram_bin, sizeof(zram_bin), "%s/zram-setup.sh", bin_dir);
    snprintf(usb_log_bin, sizeof(usb_log_bin), "%s/5s-usb-log.sh", bin_dir);
    snprintf(audio_bin, sizeof(audio_bin), "%s/5s-audio-init.sh", bin_dir);
    snprintf(optical_bin, sizeof(optical_bin), "%s/5s-optical-init.sh", bin_dir);
    snprintf(bt_bin, sizeof(bt_bin), "%s/5s-bluetooth-init.sh", bin_dir);

    char state_arg[PATH_MAX];
    snprintf(state_arg, sizeof(state_arg), "%s", state_dir);

    pid_t proxy_pid = -1;
    if (access(proxy_bin, X_OK) == 0) {
        char *proxy_argv[] = {proxy_bin, "--state-dir", state_arg, "--port", "8555", "--offline", NULL};
        proxy_pid = spawn_pinned(1, 3, 0, proxy_bin, proxy_argv);
        if (!test_mode) log_boot("5s-init: spawned cache_proxy.py --offline (pid=%d)", (int)proxy_pid);
    } else if (!test_mode) {
        log_boot("5s-init: ERROR cache_proxy.py not executable at %s", proxy_bin);
    }

    pid_t net_pid = -1;
    pid_t zram_pid = -1;
    pid_t audio_pid = -1;
    pid_t optical_pid = -1;
    pid_t bt_pid = -1;
    pid_t udev_early_pid = -1;
    pid_t readahead_pid = -1;
    pid_t udev_pid = -1;
    pid_t tty2_pid = -1;
    int wdt_fd = -1;
    pthread_t pwr_tid;
    int pwr_tid_started = 0;
    int net_started = 0;
    int deferred_started = 0;
    int bt_started = 0;
    int fast_internal_root = 0;

    if (getpid() == 1 && !test_mode) {
        fast_internal_root = is_fast_internal_root();
        log_boot("5s-init: root class=%s", fast_internal_root ? "internal-ssd" : "usb-or-overlay");
        udev_early_pid = spawn_udevd_early_async();
        if (udev_early_pid > 0) {
            log_boot("5s-init: spawned async udevd+fast-trigger (pid=%d)", (int)udev_early_pid);
        }
        if (fast_internal_root) {
            readahead_pid = spawn_ssd_readahead_async();
            if (readahead_pid > 0) {
                log_boot("5s-init: spawned SSD readahead (pid=%d)", (int)readahead_pid);
            }
            char wifi_cfg_path[PATH_MAX + 32];
            char wifi_txt_path[PATH_MAX + 32];
            snprintf(wifi_cfg_path, sizeof(wifi_cfg_path), "%.4000s/wifi_configured", state_dir);
            snprintf(wifi_txt_path, sizeof(wifi_txt_path), "%.4000s/wifi.txt", state_dir);
            int has_wifi_cfg = (access(wifi_cfg_path, F_OK) == 0 ||
                                access(wifi_txt_path, F_OK) == 0 ||
                                access("/boot/efi/wifi.txt", F_OK) == 0);
            if (has_wifi_cfg && access(net_bin, X_OK) == 0) {
                char *net_argv[] = {net_bin, "--boot", "--state-dir", state_arg, NULL};
                net_pid = spawn_pinned_prio(1, 3, 10, 1, net_bin, net_argv);
                net_started = 1;
                log_boot("5s-init: spawned 5s-net-fast.sh early on internal SSD (pid=%d)", (int)net_pid);
            }
        }
        if (is_debug_tty_enabled(state_dir)) {
            tty2_pid = spawn_debug_tty2();
            log_boot("5s-init: debug tty2 enabled (pid=%d)", (int)tty2_pid);
        }
        wdt_fd = open_hardware_watchdog();
        if (wdt_fd >= 0) {
            log_boot("5s-init: hardware watchdog armed (60s timeout)");
        }
        if (pthread_create(&pwr_tid, NULL, power_button_thread, NULL) == 0) {
            pwr_tid_started = 1;
        }
    } else {
        /* Test mode / non-PID1: start Track B immediately to preserve test contracts */
        net_started = 1;
        deferred_started = 1;
        if (access(net_bin, X_OK) == 0) {
            char *net_argv[] = {net_bin, "--boot", "--state-dir", state_arg, NULL};
            net_pid = spawn_pinned(1, 3, 10, net_bin, net_argv);
            if (!test_mode) log_boot("5s-init: spawned 5s-net-fast.sh (pid=%d)", (int)net_pid);
        }
        if (access(zram_bin, X_OK) == 0) {
            char *zram_argv[] = {zram_bin, NULL};
            zram_pid = spawn_pinned(1, 3, 5, zram_bin, zram_argv);
            if (!test_mode) log_boot("5s-init: spawned zram-setup.sh (pid=%d)", (int)zram_pid);
        }
        if (access(audio_bin, X_OK) == 0) {
            char *audio_argv[] = {audio_bin, NULL};
            audio_pid = spawn_pinned(1, 3, 10, audio_bin, audio_argv);
            if (!test_mode) log_boot("5s-init: spawned 5s-audio-init.sh (pid=%d)", (int)audio_pid);
        }
        if (access(optical_bin, X_OK) == 0) {
            char *optical_argv[] = {optical_bin, NULL};
            optical_pid = spawn_pinned(1, 3, 15, optical_bin, optical_argv);
            if (!test_mode) log_boot("5s-init: spawned 5s-optical-init.sh (pid=%d)", (int)optical_pid);
        }
    }

    /* Step 3: Track A on Physical Core 0 (CPUs 0, 2) */
    char browser_bin[PATH_MAX + 64];
    snprintf(browser_bin, sizeof(browser_bin), "%s/5s-browser-launch.sh", bin_dir);

    pid_t browser_pid = -1;
    if (access(browser_bin, X_OK) == 0) {
        char *browser_argv[] = {browser_bin, "--state-dir", state_arg, NULL};
        browser_pid = spawn_pinned(0, 2, -10, browser_bin, browser_argv);
        if (!test_mode) log_boot("5s-init: spawned 5s-browser-launch.sh (pid=%d)", (int)browser_pid);
    } else if (!test_mode) {
        log_boot("5s-init: ERROR 5s-browser-launch.sh not executable at %s", browser_bin);
    }

    /* Supervisor loop until shutdown signal */
    struct timespec last_wdt_ping = g_boot_ts;
    struct timespec last_wdt_retry = g_boot_ts;
    struct timespec last_bat_check = g_boot_ts;
    int browser_restarts = 0;
    time_t browser_window_start = g_boot_ts.tv_sec;
    int proxy_restarts = 0;
    time_t proxy_window_start = g_boot_ts.tv_sec;
    pid_t usb_log_pid = -1;
    long next_usb_log_sync_ms = 20000L;

    while (!g_shutdown_requested) {
        if (!net_started && getpid() == 1 && !test_mode) {
            int app_ready = (access("/run/5s-first-app-served", F_OK) == 0);
            if (app_ready || elapsed_ms_since(&g_boot_ts) >= 1500L) {
                net_started = 1;
                if (access(net_bin, X_OK) == 0) {
                    char *net_argv[] = {net_bin, "--boot", "--state-dir", state_arg, NULL};
                    net_pid = spawn_pinned_prio(1, 3, 10, 1, net_bin, net_argv);
                    log_boot("5s-init: spawned 5s-net-fast.sh (trigger=%s, pid=%d)",
                             app_ready ? "first-app-served" : "1.5s-timeout", (int)net_pid);
                }
            }
        }
        if (!deferred_started && getpid() == 1 && !test_mode) {
            int app_ready = (access("/run/5s-first-app-served", F_OK) == 0);
            if (app_ready || elapsed_ms_since(&g_boot_ts) >= 5000L) {
                deferred_started = 1;
                log_boot("5s-init: starting deferred Track B (trigger=%s)",
                         app_ready ? "first-app-served" : "5s-timeout");
                udev_pid = spawn_udev_trigger_async();
                if (!net_started && access(net_bin, X_OK) == 0) {
                    net_started = 1;
                    char *net_argv[] = {net_bin, "--boot", "--state-dir", state_arg, NULL};
                    net_pid = spawn_pinned_prio(1, 3, 10, 1, net_bin, net_argv);
                    log_boot("5s-init: spawned 5s-net-fast.sh (pid=%d)", (int)net_pid);
                }
                if (access(audio_bin, X_OK) == 0) {
                    char *audio_argv[] = {audio_bin, NULL};
                    audio_pid = spawn_pinned_prio(1, 3, 10, 1, audio_bin, audio_argv);
                    log_boot("5s-init: spawned 5s-audio-init.sh (pid=%d)", (int)audio_pid);
                }
                if (access(zram_bin, X_OK) == 0) {
                    char *zram_argv[] = {zram_bin, NULL};
                    zram_pid = spawn_pinned_prio(1, 3, 5, 1, zram_bin, zram_argv);
                    log_boot("5s-init: spawned zram-setup.sh (pid=%d)", (int)zram_pid);
                }
                if (access(optical_bin, X_OK) == 0) {
                    char *optical_argv[] = {optical_bin, NULL};
                    optical_pid = spawn_pinned_prio(1, 3, 15, 1, optical_bin, optical_argv);
                    log_boot("5s-init: spawned 5s-optical-init.sh (pid=%d)", (int)optical_pid);
                }
            }
        }
        if (deferred_started && !bt_started && getpid() == 1 && !test_mode) {
            int other_done = (net_pid < 0 && zram_pid < 0 && audio_pid < 0 && optical_pid < 0 && udev_pid < 0);
            int timed_out = (elapsed_ms_since(&g_boot_ts) >= 45000L);
            if (other_done || timed_out) {
                bt_started = 1;
                if (access(bt_bin, X_OK) == 0) {
                    char *bt_argv[] = {bt_bin, NULL};
                    bt_pid = spawn_pinned_prio(1, 3, 19, 1, bt_bin, bt_argv);
                    log_boot("5s-init: spawned 5s-bluetooth-init.sh (trigger=%s, pid=%d)",
                             other_done ? "after-all-devices" : "45s-timeout", (int)bt_pid);
                }
            }
        }

        if (getpid() == 1 && !test_mode && usb_log_pid < 0 &&
            elapsed_ms_since(&g_boot_ts) >= next_usb_log_sync_ms &&
            access(usb_log_bin, X_OK) == 0) {
            char *sync_argv[] = {usb_log_bin, "--sync", NULL};
            usb_log_pid = spawn_pinned_prio(1, 3, 15, 1, usb_log_bin, sync_argv);
            next_usb_log_sync_ms = elapsed_ms_since(&g_boot_ts) + 60000L;
        }

        int status = 0;
        pid_t exited = waitpid(-1, &status, WNOHANG);
        if (exited > 0) {
            if (exited == usb_log_pid) {
                usb_log_pid = -1;
            } else if (exited == browser_pid) {
                browser_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    int sig = WIFSIGNALED(status) ? WTERMSIG(status) : 0;
                    if (WIFEXITED(status) && rc == 0) {
                        log_boot("5s-init: browser exited cleanly (code 0), shutting down");
                        g_shutdown_requested = 1;
                    } else {
                        log_boot("5s-init: browser exited unexpectedly (rc=%d, sig=%d)", rc, sig);
                        if (access(usb_log_bin, X_OK) == 0) {
                            char *sync_argv[] = {usb_log_bin, "--sync", NULL};
                            (void)run_sync_cmd(usb_log_bin, sync_argv);
                        }
                        struct timespec now = {0, 0};
                        clock_gettime(CLOCK_MONOTONIC, &now);
                        if (now.tv_sec - browser_window_start > 120) {
                            browser_window_start = now.tv_sec;
                            browser_restarts = 0;
                        }
                        if (browser_restarts < 5 && access(browser_bin, X_OK) == 0) {
                            static const int delays_ms[] = {200, 1000, 2000, 5000, 10000};
                            int d = delays_ms[browser_restarts];
                            browser_restarts++;
                            log_boot("5s-init: restarting browser (%d/5) in %dms", browser_restarts, d);
                            usleep((useconds_t)d * 1000U);
                            if (!g_shutdown_requested) {
                                char *browser_argv[] = {browser_bin, "--state-dir", state_arg, NULL};
                                browser_pid = spawn_pinned(0, 2, -10, browser_bin, browser_argv);
                            }
                        } else {
                            log_boot("5s-init: browser restart limit reached; press power button to shut down.");
                        }
                    }
                }
            } else if (exited == proxy_pid) {
                proxy_pid = -1;
                if (!test_mode) {
                    log_boot("5s-init: cache_proxy.py exited (status=0x%x)", status);
                }
                struct timespec now = {0, 0};
                clock_gettime(CLOCK_MONOTONIC, &now);
                if (now.tv_sec - proxy_window_start > 120) {
                    proxy_window_start = now.tv_sec;
                    proxy_restarts = 0;
                }
                if (!g_shutdown_requested && proxy_restarts < 5 && access(proxy_bin, X_OK) == 0) {
                    static const int p_delays_ms[] = {100, 500, 1000, 2000, 5000};
                    int d = p_delays_ms[proxy_restarts];
                    proxy_restarts++;
                    if (!test_mode) log_boot("5s-init: restarting cache_proxy.py (%d/5) in %dms", proxy_restarts, d);
                    usleep((useconds_t)d * 1000U);
                    if (!g_shutdown_requested) {
                        char *proxy_argv[] = {proxy_bin, "--state-dir", state_arg, "--port", "8555", "--offline", NULL};
                        proxy_pid = spawn_pinned(1, 3, 0, proxy_bin, proxy_argv);
                    }
                }
            } else if (exited == net_pid) {
                net_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    log_boot("5s-init: 5s-net-fast.sh exited (rc=%d)", rc);
                }
            } else if (exited == zram_pid) {
                zram_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    log_boot("5s-init: zram-setup.sh exited (rc=%d)", rc);
                }
            } else if (exited == audio_pid) {
                audio_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    log_boot("5s-init: 5s-audio-init.sh exited (rc=%d)", rc);
                }
            } else if (exited == optical_pid) {
                optical_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    log_boot("5s-init: 5s-optical-init.sh exited (rc=%d)", rc);
                }
            } else if (exited == bt_pid) {
                bt_pid = -1;
                if (!test_mode) {
                    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
                    log_boot("5s-init: 5s-bluetooth-init.sh exited (rc=%d)", rc);
                }
            } else if (exited == udev_early_pid) {
                udev_early_pid = -1;
            } else if (exited == readahead_pid) {
                readahead_pid = -1;
            } else if (exited == udev_pid) {
                udev_pid = -1;
            } else if (exited == tty2_pid) {
                tty2_pid = -1;
            }
        }

        if (getpid() == 1 && !test_mode) {
            struct timespec now = {0, 0};
            clock_gettime(CLOCK_MONOTONIC, &now);
            int wdt_retry_sec = ((now.tv_sec - g_boot_ts.tv_sec) < 15) ? 2 : 10;
            if (wdt_fd >= 0 && (now.tv_sec - last_wdt_ping.tv_sec) >= 10) {
                (void)ioctl(wdt_fd, WDIOC_KEEPALIVE, 0);
                last_wdt_ping = now;
            } else if (wdt_fd < 0 && (now.tv_sec - last_wdt_retry.tv_sec) >= wdt_retry_sec) {
                last_wdt_retry = now;
                wdt_fd = open_hardware_watchdog();
                if (wdt_fd >= 0) {
                    log_boot("5s-init: hardware watchdog armed (60s timeout)");
                    last_wdt_ping = now;
                }
            }
            if ((now.tv_sec - last_bat_check.tv_sec) >= 30) {
                last_bat_check = now;
                if (check_battery_critical()) {
                    log_boot("5s-init: critical battery (<=5%%, discharging); initiating clean shutdown");
                    g_shutdown_requested = 1;
                }
            }
        }

        usleep(20000);
    }

    /* Step 4: Graceful Shutdown Checkpoint */
    if (!test_mode) log_boot("5s-init: shutdown requested, running checkpoint...");
    char ckpt_bin[PATH_MAX + 64];
    snprintf(ckpt_bin, sizeof(ckpt_bin), "%s/5s-checkpoint.sh", bin_dir);
    if (access(ckpt_bin, X_OK) == 0) {
        char *ckpt_argv[] = {ckpt_bin, "--shutdown", "--state-dir", state_arg, NULL};
        (void)run_sync_cmd(ckpt_bin, ckpt_argv);
    }

    pid_t tracked[] = {browser_pid, net_pid, zram_pid, audio_pid, optical_pid, bt_pid, proxy_pid, udev_early_pid, readahead_pid, udev_pid, tty2_pid};
    for (size_t i = 0; i < sizeof(tracked) / sizeof(tracked[0]); i++) {
        if (tracked[i] > 0) {
            (void)kill(-tracked[i], SIGTERM);
            (void)kill(tracked[i], SIGTERM);
        }
    }

    if (getpid() == 1 && !test_mode && access("/usr/bin/udevadm", X_OK) == 0) {
        char *udev_exit[] = {"/usr/bin/udevadm", "control", "--exit", NULL};
        (void)run_sync_cmd("/usr/bin/udevadm", udev_exit);
    }

    /* Wait up to 1500ms for process groups to exit cleanly */
    for (int i = 0; i < 75; i++) {
        int alive = 0;
        while (waitpid(-1, NULL, WNOHANG) > 0) {}
        for (size_t j = 0; j < sizeof(tracked) / sizeof(tracked[0]); j++) {
            if (tracked[j] > 0) {
                if (kill(tracked[j], 0) == 0) {
                    alive = 1;
                } else {
                    tracked[j] = -1;
                }
            }
        }
        if (!alive) break;
        usleep(20000);
    }

    /* Force-kill any straggling process groups */
    int any_straggler = 0;
    for (size_t j = 0; j < sizeof(tracked) / sizeof(tracked[0]); j++) {
        if (tracked[j] > 0) {
            (void)kill(-tracked[j], SIGKILL);
            (void)kill(tracked[j], SIGKILL);
            any_straggler = 1;
        }
    }
    if (any_straggler) {
        for (int i = 0; i < 25; i++) {
            while (waitpid(-1, NULL, WNOHANG) > 0) {}
            usleep(20000);
        }
    }

    if (pwr_tid_started) {
        (void)pthread_join(pwr_tid, NULL);
    }

    if (!test_mode && access(usb_log_bin, X_OK) == 0) {
        char *sync_argv[] = {usb_log_bin, "--sync", NULL};
        (void)run_sync_cmd(usb_log_bin, sync_argv);
    }

    if (wdt_fd >= 0) {
        ssize_t wn = write(wdt_fd, "V", 1);
        (void)wn;
        close(wdt_fd);
    }

    sync();
    if (getpid() == 1 && !test_mode) {
        char reb_path[PATH_MAX + 64];
        snprintf(reb_path, sizeof(reb_path), "%.4000s/reboot_requested", state_dir);
        int do_reboot = (access(reb_path, F_OK) == 0);
        if (do_reboot) {
            unlink(reb_path);
        }
        char logs_dir[PATH_MAX + 32];
        char cache_dir[PATH_MAX + 32];
        snprintf(logs_dir, sizeof(logs_dir), "%.4000s/logs", state_dir);
        snprintf(cache_dir, sizeof(cache_dir), "%.4000s/chromium_cache", state_dir);
        (void)umount("/boot/efi");
        (void)umount(cache_dir);
        (void)umount(logs_dir);
        if (access("/mnt/5s-backing", F_OK) == 0 && is_submount("/mnt/5s-backing", "/")) {
            if (mount(NULL, "/mnt/5s-backing", NULL, MS_REMOUNT | MS_RDONLY, NULL) != 0) {
                log_boot("5s-init: remount /mnt/5s-backing ro failed: %s", strerror(errno));
            }
        }
        if (mount(NULL, "/", NULL, MS_REMOUNT | MS_RDONLY, NULL) != 0) {
            log_boot("5s-init: remount / ro failed: %s", strerror(errno));
        }
        sync();
        reboot(do_reboot ? RB_AUTOBOOT : RB_POWER_OFF);
    }
    return 0;
}
