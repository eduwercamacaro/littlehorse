package io.littlehorse.examples;

import io.littlehorse.sdk.common.config.LHConfig;
import io.littlehorse.sdk.common.proto.LittleHorseGrpc.LittleHorseBlockingStub;
import io.littlehorse.sdk.common.proto.PutUserTaskDefRequest;
import io.littlehorse.sdk.common.proto.StructDef;
import io.littlehorse.sdk.common.proto.StructDefCompatibilityType;
import io.littlehorse.sdk.wfsdk.WfRunVariable;
import io.littlehorse.sdk.wfsdk.Workflow;
import io.littlehorse.sdk.wfsdk.WorkflowThread;
import io.littlehorse.sdk.wfsdk.internal.structdefutil.LHStructDefType;
import io.littlehorse.sdk.worker.LHTaskWorker;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Properties;

public class CollectionsExample {

    public static final String WF_NAME = "collections";
    public static final String EVENT = "collections-event";
    public static final int FOLLOW_UP_SECONDS = 10;

    private WfRunVariable caseId;
    private WfRunVariable event;
    private WfRunVariable proposal;
    private WfRunVariable approved;

    public Workflow getWorkflow(LHConfig config) {
        return Workflow.newWorkflow(WF_NAME, this::define, config);
    }

    public void define(WorkflowThread wf) {
        caseId = wf.declareStr("case-id").required().searchable();
        event = wf.declareStr("event");
        proposal = wf.declareStr("proposal");
        approved = wf.declareBool("approved");
        WfRunVariable done = wf.declareBool("done").withDefault(false);

        wf.doWhile(done.isEqualTo(false), loop -> {
            loop.execute("collections-waiting", caseId);
            event.assign(loop.waitForEvent(EVENT).registeredAs(String.class));
            loop.doIf(event.isEqualTo("PAYMENT_RECEIVED"), paid -> {
                        paid.execute("collections-payment", caseId);
                        done.assign(true);
                    })
                    .doElseIf(event.isEqualTo("PROMISED_PAYMENT"), this::delayedAction)
                    .doElseIf(event.isEqualTo("REQUESTED_EXTENSION"), this::delayedAction)
                    .doElseIf(event.isEqualTo("CONTACT_ATTEMPTED"), this::reviewAction);
        });
    }

    private void reviewAction(WorkflowThread thread) {
        proposal.assign(thread.execute("collections-propose", caseId, event));
        approved.assign(thread.assignUserTask(ApprovalForm.NAME, "collector", null)
                .withNotes(proposal)
                .get("approved"));
        thread.execute("collections-decision", caseId, approved);
    }

    private void delayedAction(WorkflowThread thread) {
        reviewAction(thread);
        thread.doIf(approved, accepted -> {
            accepted.execute("collections-delay", caseId, FOLLOW_UP_SECONDS);
            accepted.sleepSeconds(FOLLOW_UP_SECONDS);
            accepted.execute("collections-follow-up", caseId, event);
        });
    }

    public static Properties getConfigProps() throws IOException {
        Properties props = new Properties();
        Path configPath = Path.of(System.getProperty("user.home"), ".config/littlehorse.config");
        if (Files.exists(configPath)) {
            try (InputStream configFile = Files.newInputStream(configPath)) {
                props.load(configFile);
            }
        }
        return props;
    }

    public static List<LHTaskWorker> getTaskWorkers(LHConfig config) {
        CollectionsWorker executable = new CollectionsWorker();
        List<LHTaskWorker> workers = List.of(
                new LHTaskWorker(executable, "collections-waiting", config),
                new LHTaskWorker(executable, "collections-payment", config),
                new LHTaskWorker(executable, "collections-propose", config),
                new LHTaskWorker(executable, "collections-decision", config),
                new LHTaskWorker(executable, "collections-delay", config),
                new LHTaskWorker(executable, "collections-follow-up", config));

        Runtime.getRuntime().addShutdownHook(new Thread(() -> workers.forEach(LHTaskWorker::close)));
        return workers;
    }

    public static void main(String[] args) throws IOException {
        LHConfig config = new LHConfig(getConfigProps());
        LittleHorseBlockingStub client = config.getBlockingStub();
        Workflow workflow = new CollectionsExample().getWorkflow(config);
        List<LHTaskWorker> workers = getTaskWorkers(config);

        StructDef approvalForm = client.putStructDef(new LHStructDefType(ApprovalForm.class)
                .toPutStructDefRequest().toBuilder()
                        .setAllowedUpdates(StructDefCompatibilityType.NO_SCHEMA_UPDATES)
                        .build());
        client.putUserTaskDef(PutUserTaskDefRequest.newBuilder()
                .setName(ApprovalForm.NAME)
                .setResultStructDefId(approvalForm.getId())
                .build());

        for (LHTaskWorker worker : workers) {
            worker.registerTaskDef();
        }

        // registeredAs(String.class) registers the event definition with the workflow.
        workflow.registerWfSpec(config);

        for (LHTaskWorker worker : workers) {
            worker.start();
        }
    }
}
