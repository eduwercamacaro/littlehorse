# Processor node end-to-end latency export at INFO

Research date: December 1, 2026. Scope: the current LittleHorse checkout, Kafka Streams 4.4.0, and Micrometer 1.15.1. Dependency versions come from [gradle.properties](../../gradle.properties#L3). This analysis does not inspect a deployed server.

## Finding

**LittleHorse does not export `kafka_stream_processor_node_record_e2e_latency_max` at `LHS_METRICS_LEVEL=INFO`.** Kafka records this processor node metric at INFO, but LittleHorse rejects it during meter registration. DEBUG also rejects it; TRACE permits it. [LittleHorse filter rules](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/ServerFilterRules.java#L15), [Kafka processor node metrics](https://kafka.apache.org/44/operations/monitoring/#processor-node-metrics).

| LittleHorse metrics level | Export filter result for this metric |
| --- | --- |
| INFO | Denied |
| DEBUG | Denied |
| TRACE | Permitted |

## Evidence

1. `getServerMetricLevel()` defaults `LHS_METRICS_LEVEL` to INFO. The level configures both Kafka Streams' `metrics.recording.level` and the Prometheus exporter filter. `LHS_STREAMS_METRICS_LEVEL` is listed as deprecated and does not select the exporter rules. [Level selection](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L497), [Streams configuration](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L1193), [exporter initialization](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/PrometheusMetricExporter.java#L31), [deprecated key](../../server/src/main/java/io/littlehorse/common/LHServerConfig.java#L239).
2. The exporter installs its filters before binding `KafkaStreamsMetrics` for the core and optional timer topologies. [Exporter binding](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/PrometheusMetricExporter.java#L52).
3. INFO rules contain `deny("kafka_stream_processor")` at line 49, with no earlier allow rule for the requested metric. DEBUG contains the same deny at line 90. TRACE has no deny matching this metric. [Rules](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/ServerFilterRules.java#L15).
4. A rule replaces underscores with dots and matches `Meter.Id.getName()` by prefix. Therefore the deny matches `kafka.stream.processor.node.record.e2e.latency.max`, whose Prometheus representation is the requested underscore name. [Rule implementation](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/ServerFilterRule.java#L17).
5. Kafka 4.4 documents `record-e2e-latency-*` in the processor node metric group as INFO metrics for source and terminal nodes. The maximum measures latency from the record timestamp in milliseconds. Terminal observations use a batch completion timestamp, so they can overestimate individual record latency. The separate state store metric family has different recording levels. [Kafka monitoring documentation](https://kafka.apache.org/44/operations/monitoring/#processor-node-metrics). The cached Kafka 4.4.0 sources also confirm `RecordingLevel.INFO` in `ProcessorNodeMetrics.e2ELatencySensor()` at lines 133–149.

## How to expose it

For a narrow change, insert the following before the broad processor deny in `INFO_RULES`. Add it to `DEBUG_RULES` too if DEBUG should include it:

```java
accept("kafka_stream_processor_node_record_e2e_latency_max"),
```

Kafka collection can remain at INFO because this particular sensor already records at INFO. Alternatively, `LHS_METRICS_LEVEL=TRACE` permits it with the existing code, while also enabling the wider TRACE collection and export rules. [Kafka recording level](https://kafka.apache.org/44/operations/monitoring/#processor-node-metrics), [LittleHorse rules](../../server/src/main/java/io/littlehorse/server/monitoring/metrics/ServerFilterRules.java#L95).

## Verification

Compiled the current `ServerFilterRule`, `ServerFilterRules`, and `ServerMetricFilter` source classes in a temporary directory against cached Micrometer 1.15.1 dependencies. Registered a synthetic gauge with the metric's dotted name in a real `PrometheusMeterRegistry` and checked its scrape output. All four assertions passed:

```text
INFO: exported=false
DEBUG: exported=false
TRACE: exported=true
INFO with specific allow: exported=true
```

This verifies filtering and Prometheus naming. It does not verify Kafka metric population or a running server's scrape endpoint. No server implementation was changed.
