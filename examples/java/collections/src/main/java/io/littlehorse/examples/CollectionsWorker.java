package io.littlehorse.examples;

import io.littlehorse.sdk.worker.LHTaskMethod;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public class CollectionsWorker {

    private static final Logger log = LoggerFactory.getLogger(CollectionsWorker.class);

    @LHTaskMethod("collections-waiting")
    public void waiting(String caseId) {
        log.info("Case {}: waiting for a collections event", caseId);
    }

    @LHTaskMethod("collections-payment")
    public void payment(String caseId) {
        log.info("Case {}: payment received, closing the case", caseId);
    }

    @LHTaskMethod("collections-propose")
    public String propose(String caseId, String event) {
        String action =
                switch (event) {
                    case "PROMISED_PAYMENT" -> "Wait for the promised payment, then follow up.";
                    case "REQUESTED_EXTENSION" -> "Grant the requested extension, then follow up.";
                    case "CONTACT_ATTEMPTED" -> "Review the contact attempt and decide on the next action.";
                    default -> throw new IllegalArgumentException("Unsupported collections event: " + event);
                };
        String proposal = "Case %s (%s): %s".formatted(caseId, event, action);
        log.info("{}", proposal);
        return proposal;
    }

    @LHTaskMethod("collections-decision")
    public void decision(String caseId, boolean approved) {
        log.info("Case {}: proposed action {}", caseId, approved ? "approved" : "rejected");
    }

    @LHTaskMethod("collections-delay")
    public void delay(String caseId, int seconds) {
        // The workflow's Sleep node handles the delay without blocking a task worker.
        log.info("Case {}: scheduling follow-up in {} seconds", caseId, seconds);
    }

    @LHTaskMethod("collections-follow-up")
    public void followUp(String caseId, String event) {
        log.info("Case {}: following up after {}", caseId, event);
    }
}
