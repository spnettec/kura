/*******************************************************************************
 * Copyright (c) 2019, 2021 Eurotech and/or its affiliates and others
 *
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 *
 * SPDX-License-Identifier: EPL-2.0
 *
 * Contributors:
 *  Eurotech
 *******************************************************************************/
package org.eclipse.kura.core.internal.linux.executor;

import static java.nio.charset.StandardCharsets.UTF_8;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.StringTokenizer;
import java.util.function.Consumer;
import java.util.stream.Collectors;

import org.apache.commons.exec.CommandLine;
import org.apache.commons.exec.DefaultExecutor;
import org.apache.commons.exec.ExecuteException;
import org.apache.commons.exec.ExecuteWatchdog;
import org.apache.commons.exec.Executor;
import org.apache.commons.exec.PumpStreamHandler;
import org.apache.commons.exec.environment.EnvironmentUtils;
import org.apache.commons.io.output.NullOutputStream;
import org.eclipse.kura.core.linux.executor.LinuxExitStatus;
import org.eclipse.kura.core.linux.executor.LinuxPid;
import org.eclipse.kura.core.linux.executor.LinuxResultHandler;
import org.eclipse.kura.core.linux.executor.LinuxSignal;
import org.eclipse.kura.executor.Command;
import org.eclipse.kura.executor.CommandStatus;
import org.eclipse.kura.executor.Pid;
import org.eclipse.kura.executor.Signal;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public class ExecutorUtil {

    private static final Logger logger = LoggerFactory.getLogger(ExecutorUtil.class);
    private static final String FAILED_TO_GET_PID_MESSAGE = "Failed to get pid for command '{}'";
    private static final File TEMP_DIR = new File(System.getProperty("java.io.tmpdir"));
    private static final String DEFAULT_COMMAND_USERNAME = "kura";
    private static final Path MANAGED_EXECUTOR = Path.of("/usr/libexec/kura-command-executor/cohort.json");
    private static final String MANAGED_EXECUTOR_CLIENT = "/usr/libexec/kura-command-executor/kura_command_executor.py";

    private String commandUsername;

    public ExecutorUtil() {
        this.commandUsername = DEFAULT_COMMAND_USERNAME;
    }

    public ExecutorUtil(String commandUsername) {
        this.commandUsername = commandUsername;
    }

    public String getCommandUsername() {
        return commandUsername;
    }

    public void setCommandUsername(String commandUsername) {
        this.commandUsername = commandUsername;
    }

    public CommandStatus executeUnprivileged(Command command) {
        try {
            return executeSync(command, buildUnprivilegedCommand(command), false);
        } catch (IllegalArgumentException e) {
            return rejectedCommand(command, e.getMessage());
        }
    }

    public void executeUnprivileged(Command command, Consumer<CommandStatus> callback) {
        final CommandLine commandLine;
        try {
            commandLine = buildUnprivilegedCommand(command);
        } catch (IllegalArgumentException e) {
            callback.accept(rejectedCommand(command, e.getMessage()));
            return;
        }
        executeAsync(command, commandLine, callback, false);
    }

    public CommandStatus executePrivileged(Command command) {
        CommandLine commandLine = buildPrivilegedCommand(command);
        return executeSync(command, commandLine, true);
    }

    public void executePrivileged(Command command, Consumer<CommandStatus> callback) {
        CommandLine commandLine = buildPrivilegedCommand(command);
        executeAsync(command, commandLine, callback, true);
    }

    public boolean stopUnprivileged(Pid pid, Signal signal) {
        boolean isStopped = true;
        if (isRunning(pid)) {
            Command killCommand = new Command(buildKillCommand(pid, signal));
            killCommand.setTimeout(60);
            killCommand.setSignal(signal);
            CommandStatus commandStatus = executeUnprivileged(killCommand);
            isStopped = commandStatus.getExitStatus().isSuccessful();
        }
        return isStopped;
    }

    public boolean killUnprivileged(String[] commandLine, Signal signal) {
        boolean isKilled = true;
        Map<String, Pid> pids = getPids(commandLine);
        for (Pid pid : pids.values()) {
            isKilled &= stopUnprivileged(pid, signal);
        }
        return isKilled;
    }

    public boolean stopPrivileged(Pid pid, Signal signal) {
        boolean isStopped = true;
        if (isRunning(pid)) {
            Command killCommand = new Command(buildKillCommand(pid, signal));
            killCommand.setTimeout(60);
            killCommand.setSignal(signal);
            CommandStatus commandStatus = executePrivileged(killCommand);
            isStopped = commandStatus.getExitStatus().isSuccessful();
        }
        return isStopped;
    }

    public boolean killPrivileged(String[] commandLine, Signal signal) {
        boolean isKilled = true;
        Map<String, Pid> pids = getPids(commandLine);
        for (Pid pid : pids.values()) {
            isKilled &= stopPrivileged(pid, signal);
        }
        return isKilled;
    }

    public boolean isRunning(Pid pid) {
        boolean isRunning = false;
        String pidString = ((Integer) pid.getPid()).toString();
        String psCommand = "ps -p " + pidString;
        CommandLine commandLine = CommandLine.parse(psCommand);
        Executor executor = getExecutor();

        final ByteArrayOutputStream out = createStream();
        final ByteArrayOutputStream err = createStream();
        final PumpStreamHandler handler = new PumpStreamHandler(out, err);

        executor.setStreamHandler(handler);
        executor.setWorkingDirectory(TEMP_DIR);
        executor.setExitValue(0);
        int exitValue;
        try {
            exitValue = executor.execute(commandLine);
            if (exitValue == 0 && new String(out.toByteArray(), UTF_8).contains(pidString)) {
                isRunning = true;
            }
        } catch (IOException e) {
            logger.warn("Failed to check if process with pid {} is running", pidString);
        }
        return isRunning;
    }

    public boolean isRunning(String[] commandLine) {
        return !getPids(commandLine).isEmpty();
    }

    public Map<String, Pid> getPids(String[] commandLine) {
        Map<String, Pid> pids = new HashMap<>();
        CommandLine psCommandLine = new CommandLine("ps");
        psCommandLine.addArgument("-ax");
        Executor executor = getExecutor();

        final ByteArrayOutputStream out = createStream();
        final ByteArrayOutputStream err = createStream();
        final PumpStreamHandler handler = new PumpStreamHandler(out, err);

        executor.setStreamHandler(handler);
        executor.setWorkingDirectory(TEMP_DIR);
        executor.setExitValue(0);
        int exitValue = 1;
        try {
            exitValue = executor.execute(psCommandLine);
        } catch (IOException e) {
            logger.debug(FAILED_TO_GET_PID_MESSAGE, commandLine, e);
        }
        if (exitValue == 0) {
            pids = parsePids(out, commandLine);
        }
        return pids;
    }

    public static void stopStreamHandler(Executor executor) {
        try {
            if (executor.getStreamHandler() != null) {
                executor.getStreamHandler().stop();
            }
        } catch (IOException e) {
            logger.warn("Failed to stop stream handlers", e);
        }
    }

    private Map<String, Pid> parsePids(ByteArrayOutputStream out, String[] commandLine) {
        Map<String, Integer> pids = new HashMap<>();
        String pid;
        String[] output = new String(out.toByteArray(), UTF_8).split("\n");
        for (String line : output) {
            StringTokenizer st = new StringTokenizer(line);
            pid = st.nextToken();
            st.nextElement();
            st.nextElement();
            st.nextElement();

            // get the remainder of the line showing the command that was issued
            line = line.substring(line.indexOf(st.nextToken()));
            if (checkLine(line, commandLine)) {
                pids.put(line, Integer.parseInt(pid));
            }
        }
        // Sort pids in reverse order (useful when stop processes...)
        return pids.entrySet().stream().sorted(Map.Entry.<String, Integer>comparingByValue().reversed())
                .collect(Collectors.toMap(Map.Entry::getKey, e -> new LinuxPid(e.getValue()), (e1, e2) -> e1,
                        LinkedHashMap::new));
    }

    private boolean checkLine(String line, String[] tokens) {
        return Arrays.stream(tokens).parallel().allMatch(line::contains);
    }

    private CommandStatus executeSync(Command command, CommandLine commandLine, boolean applyLaunchEnvironment) {
        CommandStatus commandStatus = new CommandStatus(command, new LinuxExitStatus(0));
        commandStatus.setOutputStream(command.getOutputStream());
        commandStatus.setErrorStream(command.getErrorStream());
        commandStatus.setInputStream(command.getInputStream());

        Executor executor = configureExecutor(command);

        int exitStatus = 0;
        logger.debug("Executing command with {} arguments", command.getCommandLine().length);
        try {
            // Unprivileged environment belongs after the identity change, not on su.
            Map<String, String> environment = applyLaunchEnvironment ? command.getEnvironment() : null;
            if (environment != null && !environment.isEmpty()) {
                Map<String, String> currentEnv = EnvironmentUtils.getProcEnvironment();
                currentEnv.putAll(environment);
                exitStatus = executor.execute(commandLine, currentEnv);
            } else {
                exitStatus = executor.execute(commandLine);
            }
        } catch (ExecuteException e) {
            exitStatus = e.getExitValue();
            logger.debug("Command returned error code {}", exitStatus, e);
        } catch (IOException e) {
            exitStatus = 1;
            logger.debug("Command execution failed", e);
        } finally {
            stopStreamHandler(executor);
            commandStatus.setExitStatus(new LinuxExitStatus(exitStatus));
            commandStatus.setTimedout(executor.getWatchdog().killedProcess());
        }

        return commandStatus;
    }

    private Executor configureExecutor(Command command) {
        Executor executor = getExecutor();
        int timeout = command.getTimeout();
        ExecuteWatchdog watchdog = timeout <= 0 ? new ExecuteWatchdog(ExecuteWatchdog.INFINITE_TIMEOUT)
                : new ExecuteWatchdog(timeout * 1000L);
        executor.setWatchdog(watchdog);

        OutputStream out = command.getOutputStream();
        OutputStream err = command.getErrorStream();
        InputStream in = command.getInputStream();
        FlushPumpStreamHandler handler;
        if (out != null && err != null) {
            handler = new FlushPumpStreamHandler(out, err, in);
        } else if (out != null) {
            handler = new FlushPumpStreamHandler(out, NullOutputStream.INSTANCE, in);
        } else if (err != null) {
            handler = new FlushPumpStreamHandler(NullOutputStream.INSTANCE, err, in);
        } else {
            handler = new FlushPumpStreamHandler(NullOutputStream.INSTANCE, NullOutputStream.INSTANCE, in);
        }
        executor.setStreamHandler(handler);

        executor.setWorkingDirectory(workingDirectory(command));
        return executor;
    }

    private File workingDirectory(Command command) {
        String directory = command.getDirectory();
        return directory == null || directory.isEmpty() || !Files.isDirectory(Paths.get(directory))
                ? TEMP_DIR : new File(directory);
    }

    protected Executor getExecutor() {
        return new DefaultExecutor();
    }

    private void executeAsync(Command command, CommandLine commandLine, Consumer<CommandStatus> callback,
            boolean applyLaunchEnvironment) {
        CommandStatus commandStatus = new CommandStatus(command, new LinuxExitStatus(0));
        commandStatus.setOutputStream(command.getOutputStream());
        commandStatus.setErrorStream(command.getErrorStream());
        commandStatus.setInputStream(command.getInputStream());

        Executor executor = configureExecutor(command);

        LinuxResultHandler resultHandler = new LinuxResultHandler(callback, executor);
        resultHandler.setStatus(commandStatus);

        logger.debug("Executing command with {} arguments", command.getCommandLine().length);
        try {
            Map<String, String> environment = applyLaunchEnvironment ? command.getEnvironment() : null;
            if (environment != null && !environment.isEmpty()) {
                Map<String, String> currentEnv = EnvironmentUtils.getProcEnvironment();
                currentEnv.putAll(environment);
                executor.execute(commandLine, currentEnv, resultHandler);
            } else {
                executor.execute(commandLine, resultHandler);
            }
        } catch (IOException e) {
            stopStreamHandler(executor);
            commandStatus.setExitStatus(new LinuxExitStatus(1));
            logger.error("Command execution failed", e);
        }
    }

    private String[] buildKillCommand(Pid pid, Signal signal) {
        Integer pidNumber = pid.getPid();
        if (logger.isInfoEnabled()) {
            logger.info("Attempting to send {} to process with pid {}", ((LinuxSignal) signal).name(), pidNumber);
        }
        return new String[] { "kill", "-" + signal.getSignalNumber(), String.valueOf(pidNumber) };
    }

    private CommandLine buildUnprivilegedCommand(Command command) {
        final String username = this.commandUsername;
        if (username == null || username.isEmpty()) {
            throw new IllegalArgumentException("Command username must be specified");
        }
        requireArgument(username);
        String[] arguments = command.getCommandLine();
        if (arguments == null || arguments.length == 0 || arguments[0] == null || arguments[0].isEmpty()) {
            throw new IllegalArgumentException("Command executable must be specified");
        }
        for (String argument : arguments) {
            requireArgument(argument);
        }

        // These trusted launchers run before the requested PATH/environment is applied.
        List<String> c = new ArrayList<>(Arrays.asList("/usr/bin/env", "--"));
        Map<String, String> env = command.getEnvironment();
        if (env != null && !env.isEmpty()) {
            for (Map.Entry<String, String> entry : env.entrySet()) {
                String name = entry.getKey();
                requireArgument(name);
                requireArgument(entry.getValue());
                if (name.isEmpty() || name.indexOf('=') >= 0) {
                    throw new IllegalArgumentException("Invalid command environment name");
                }
                c.add(name + "=" + entry.getValue());
            }
        }
        int timeout = command.getTimeout();
        if (timeout > 0) {
            c.add("/usr/bin/timeout");
            Signal signal = command.getSignal() == null ? LinuxSignal.SIGTERM : command.getSignal();
            c.add("--signal=" + signal.getSignalNumber());
            c.add("--");
            c.add(Integer.toString(timeout));
        }
        if (command.isExecutedInAShell()) {
            c.add("/bin/sh");
            c.add("-c");
            c.add(command.toString());
        } else {
            // Give env a fixed executable so a command name containing '=' is
            // never mistaken for another environment assignment.
            c.add("/bin/sh");
            c.add("-c");
            c.add("exec \"$@\"");
            c.add("kura-command");
            c.addAll(Arrays.asList(arguments));
        }
        // A cap-free, NNP-constrained service already running as the requested
        // identity cannot use setuid su. Keep the same argument/environment
        // boundary, and bypass su only after checking the live kernel identity.
        if (UnprivilegedProcessIdentity.isCurrentUser(username)) {
            CommandLine commandLine = new CommandLine(c.get(0));
            commandLine.addArguments(c.subList(1, c.size()).toArray(new String[0]), false);
            return commandLine;
        }
        if (DEFAULT_COMMAND_USERNAME.equals(username)
                && "kurad".equals(ProcessHandle.current().info().user().orElse(""))
                && Files.isRegularFile(MANAGED_EXECUTOR, LinkOption.NOFOLLOW_LINKS)) {
            String directory;
            try {
                directory = workingDirectory(command).toPath().toRealPath().toString();
            } catch (IOException e) {
                throw new IllegalArgumentException("Cannot resolve the command working directory", e);
            }
            CommandLine commandLine = new CommandLine("/usr/bin/python3");
            commandLine.addArguments(new String[] { "-I", "-B", MANAGED_EXECUTOR_CLIENT, "client",
                    directory }, false);
            commandLine.addArguments(c.toArray(new String[0]), false);
            return commandLine;
        }
        String script = "exec " + c.stream().map(ExecutorUtil::shellArgument).collect(Collectors.joining(" "));
        CommandLine commandLine = new CommandLine("/usr/bin/su");
        commandLine.addArgument("--shell=/bin/sh", false);
        commandLine.addArgument("--command", false);
        commandLine.addArgument(script, false);
        commandLine.addArgument("--", false);
        commandLine.addArgument(username, false);
        return commandLine;
    }

    private static void requireArgument(String value) {
        if (value == null || value.indexOf('\0') >= 0) {
            throw new IllegalArgumentException("Command arguments must be non-null and contain no NUL");
        }
    }

    private static String shellArgument(String value) {
        return "'" + value.replace("'", "'\"'\"'") + "'";
    }

    private CommandStatus rejectedCommand(Command command, String message) {
        CommandStatus status = new CommandStatus(command, new LinuxExitStatus(1));
        status.setOutputStream(command.getOutputStream());
        status.setErrorStream(command.getErrorStream());
        status.setInputStream(command.getInputStream());
        if (command.getErrorStream() != null) {
            try {
                command.getErrorStream().write(message.getBytes(UTF_8));
            } catch (IOException e) {
                logger.debug("Cannot report rejected command", e);
            }
        }
        return status;
    }

    private CommandLine buildPrivilegedCommand(Command command) {
        CommandLine commandLine;
        if (command.isExecutedInAShell()) {
            commandLine = new CommandLine("/bin/sh");
            commandLine.addArgument("-c");
            commandLine.addArgument(command.toString(), false);
        } else {
            String[] tokens = command.getCommandLine();
            commandLine = new CommandLine(tokens[0]);
            for (int i = 1; i < tokens.length; i++) {
                commandLine.addArgument(tokens[i], false);
            }
        }
        return commandLine;
    }

    protected ByteArrayOutputStream createStream() {
        return new ByteArrayOutputStream();
    }
}
