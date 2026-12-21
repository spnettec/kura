#!/bin/sh

# Kura should be installed to the @kura.install.dir@ directory.
export PATH=/bin:/usr/bin:/sbin:/usr/sbin:/usr/local/bin:/opt/jvm/bin:/usr/java/bin:$PATH
export MALLOC_ARENA_MAX=1
# Keep PID, logs and generated runtime files private regardless of caller mask.
umask 077

DIR=$(cd "$(dirname "$0")/.." && pwd) || exit 1
cd "$DIR" || exit 1

# YOFC-KURA-PACKAGED-NM-ARGS-V1
# The vendor unit supplies the fixed path. An unconfigured gateway still
# starts normally. Once sealed, losing the argument file must block startup.
if [ -n "${KURA_NM_STARTUP_ARGS:-}" ]; then
  if [ "$KURA_NM_STARTUP_ARGS" != /etc/kura-startup/nm-owner.jvm.args ]; then
    echo "Unsupported packaged NM argument path" >&2
    exit 1
  fi
  if [ -e "$KURA_NM_STARTUP_ARGS" ] || [ -L "$KURA_NM_STARTUP_ARGS" ] ||
     [ -e /etc/kura-startup/nm-native-ownership-profile.json ] ||
     [ -L /etc/kura-startup/nm-native-ownership-profile.json ]; then
    if [ -n "${KURA_JVM_ARGS_FILE:-}" ] ||
       [ -L /etc/kura-startup ] ||
       [ "$(stat -c '%u:%g:%a' /etc/kura-startup)" != 0:0:755 ] ||
       [ -L "$KURA_NM_STARTUP_ARGS" ] ||
       [ "$(stat -c '%u:%g:%a:%h' "$KURA_NM_STARTUP_ARGS")" != 0:0:644:1 ]; then
      echo "Packaged NM startup requires the original Root-owned argument file" >&2
      exit 1
    fi
    KURA_JVM_ARGS_FILE="$KURA_NM_STARTUP_ARGS"
    unset JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS
  fi
fi

# YOFC-KURA-ORDINARY-JVM-ARGS-V1
# Optional administrator-owned argument file. With no setting the historical
# launcher remains unchanged; this is independent of management-agent presence.
set --
if [ -n "${KURA_JVM_ARGS_FILE:-}" ]; then
  case "$KURA_JVM_ARGS_FILE" in
    /*) ;;
    *) echo "KURA_JVM_ARGS_FILE must be absolute" >&2; exit 1 ;;
  esac
  if [ ! -f "$KURA_JVM_ARGS_FILE" ] || [ -L "$KURA_JVM_ARGS_FILE" ] || [ ! -r "$KURA_JVM_ARGS_FILE" ]; then
    echo "KURA_JVM_ARGS_FILE must be a readable regular file" >&2
    exit 1
  fi
  set -- "@$KURA_JVM_ARGS_FILE"
elif [ -f /etc/kura-startup/compact-jvm ] && [ ! -L /etc/kura-startup/compact-jvm ] &&
     [ ! -L /etc/kura-startup ] &&
     [ "$(stat -c '%u:%g:%a' /etc/kura-startup)" = 0:0:755 ] &&
     [ "$(stat -c '%u:%g:%a:%h:%s' /etc/kura-startup/compact-jvm)" = 0:0:644:1:0 ]; then
  # Opt-in for small gateways. Keep tiered compilation, defer compilation of less frequent paths.
  # The empty marker contains no JVM options. Explicit administrator and sealed NM arguments take priority.
  set -- -XX:+UseSerialGC -XX:CompileThresholdScaling=3.0
fi

# Older installed launchers may have started a JVM without the instance lock.
if pgrep -f '.*java.*org\.eclipse\.equinox\..*' >/dev/null; then
    echo "Failed to start Kura. It is already running ..." >> /var/log/kura-console.log
    exit 1
fi

# set up the configuration area
# Use the same credential for the installed service and direct launchers.
. "${DIR}/bin/kura_credential_env.sh" || exit 1

configuration=/tmp/.kura/configuration
if [ "${CACHE_DIRECTORY:-}" = /var/cache/kura-main-framework ]; then
    configuration="$CACHE_DIRECTORY/configuration"
fi
# The cache is opt-in and only applies to this packaged compact profile.
# No configurable JVM argument is read from the cache or the helper's stdout.
if [ "$configuration" = /var/cache/kura-main-framework/configuration ] &&
   [ "${1:-}" = -XX:+UseSerialGC ] && [ -d /var/cache/kura-startup-v1 ] &&
   [ -z "${KURA_CONTROLLED_RECOVERY_ID:-}" ] && [ ! -e /var/lib/kura-recovery-launch ]; then
    mode=$(python3 -I -B "${DIR}/bin/kura_framework_config.py" "${DIR}" "$configuration" --startup-cache) || exit 1
    case "$mode" in
        equinox|combined)
            set -- "$@" -Dosgi.sharedConfiguration.area=file:/var/cache/kura-startup-v1/ -Dosgi.checkConfiguration=true
            if [ "$mode" = combined ]; then
                set -- "$@" -Xshare:auto -XX:SharedArchiveFile=/var/cache/kura-startup-v1/kura.jsa
            fi ;;
    esac
else
    python3 -I -B "${DIR}/bin/kura_framework_config.py" "${DIR}" "$configuration" || exit 1
fi

# A failed console redirection in the child would publish the PID of a dead process.
exec 4>>/var/log/kura-console.log || exit 1
# Open the PID file before starting a process that maintenance must be able to find.
exec 3>/var/run/kura.pid || exit 1
nohup python3 -I "${DIR}/bin/kura_key_store.py" exec-java "$@" \
        -Xms@kura.mem.size@ -Xmx@kura.mem.size@ \
        -XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=log/kura-heapdump.hprof \
        -XX:ErrorFile=log/kura-error.log \
        -XX:+IgnoreUnrecognizedVMOptions \
        --add-opens java.base/java.lang=ALL-UNNAMED --add-opens java.base/java.util=ALL-UNNAMED \
        --add-modules=ALL-SYSTEM \
        -Dkura.os.version=@kura.os.version@ \
        -Dkura.arch=@kura.arch@ \
        -Dtarget.device=@target.device@ \
        -Dorg.eclipse.kura.core.crypto.secretKey="$KURA_CRYPTO_SECRET_KEY" \
        -Declipse.ignoreApp=true \
        -Dkura.home=${DIR} \
        -Dkura.configuration=file:${DIR}/framework/kura.properties \
        -Dkura.custom.configuration=file:${DIR}/user/kura_custom.properties \
        -Ddpa.configuration=${DIR}/packages/dpa.properties \
        -Dlog4j.configurationFile=file:${DIR}/log4j/log4j.xml \
        -Dlog4j2.disable.jmx=true \
        -Djdk.tls.trustNameService=true \
        -Dtruffle.UseFallbackRuntime=true \
        -Dosgi.console=5002 \
        -Declipse.consoleLog=true \
        -jar ${DIR}/plugins/org.eclipse.equinox.launcher-@org.eclipse.equinox.launcher.version@.jar \
        -configuration "$configuration" >&4 2>&1 4>&- 3>&- &

KURA_PID=$!
if ! printf '%s\n' "$KURA_PID" >&3; then
    kill "$KURA_PID" 2>/dev/null
    wait "$KURA_PID" 2>/dev/null
    exit 1
fi
exec 3>&-
echo "Kura Started (pid=$KURA_PID) ..." >&4
