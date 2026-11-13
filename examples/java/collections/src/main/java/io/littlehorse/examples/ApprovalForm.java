package io.littlehorse.examples;

import io.littlehorse.sdk.worker.LHStructDef;
import io.littlehorse.sdk.worker.LHStructField;

@LHStructDef(value = ApprovalForm.NAME, description = "A collector's decision on a proposed action.")
public class ApprovalForm {

    public static final String NAME = "collections-approval";

    @LHStructField(description = "Whether the proposed collections action is approved.")
    private boolean approved;

    public boolean isApproved() {
        return approved;
    }

    public void setApproved(boolean approved) {
        this.approved = approved;
    }
}
