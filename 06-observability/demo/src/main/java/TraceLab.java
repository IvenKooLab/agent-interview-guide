import io.opentelemetry.api.trace.*;
import io.opentelemetry.context.*;
import io.opentelemetry.exporter.otlp.http.trace.OtlpHttpSpanExporter;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.*;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import java.net.URI;
import java.util.concurrent.*;

public class TraceLab {
    static String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) throw new IllegalArgumentException(name);
        return value;
    }

    static void run(Tracer tracer, boolean detached) throws Exception {
        Span root = tracer.spanBuilder("agent.run").startSpan();
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try (Scope scope = root.makeCurrent()) {
            root.setAttribute("langfuse.observation.type", "agent");
            root.addEvent("plan.ready");
            Callable<Boolean> call = () -> {
                for (int i = 1; i <= 2; i++) {
                    Span tool = tracer.spanBuilder("tool.lookup").startSpan();
                    try (Scope child = tool.makeCurrent()) {
                        tool.setAttribute("langfuse.observation.type", "tool");
                        tool.setAttribute("app.attempt", i);
                        tool.setAttribute("app.call_id", "demo-lookup");
                        if (i == 1) {
                            tool.setStatus(StatusCode.ERROR, "simulated timeout");
                            continue;
                        }
                        tool.setStatus(StatusCode.OK);
                        return true;
                    } finally {
                        tool.end();
                    }
                }
                return false;
            };
            boolean ok = pool.submit(detached ? call : Context.current().wrap(call))
                             .get(10, TimeUnit.SECONDS);
            if (!ok) throw new IllegalStateException("lookup failed");
            root.addEvent("result.verified");
            root.setStatus(StatusCode.OK);
        } catch (Exception ex) {
            root.setStatus(StatusCode.ERROR);
            throw ex;
        } finally {
            pool.shutdownNow();
            root.end();
        }
    }

    public static void main(String[] args) throws Exception {
        boolean detached = Boolean.getBoolean("detached");
        var memory = InMemorySpanExporter.create();
        var builder = SdkTracerProvider.builder()
            .addSpanProcessor(SimpleSpanProcessor.create(memory));
        if (Boolean.getBoolean("export")) {
            URI uri = URI.create(required("LANGFUSE_BASE_URL"));
            if (!("https".equals(uri.getScheme()) ||
                ("http".equals(uri.getScheme()) && "127.0.0.1".equals(uri.getHost()))))
                throw new IllegalArgumentException("Use HTTPS or local loopback");
            var exporter = OtlpHttpSpanExporter.builder()
                .setEndpoint(uri.resolve("/api/public/otel/v1/traces").toString())
                .addHeader("Authorization", "Bearer " + required("LANGFUSE_SECRET_KEY"))
                .addHeader("langfuse-project-id", required("LANGFUSE_PROJECT_ID"))
                .addHeader("x-langfuse-ingestion-version", "4")
                .build();
            builder.addSpanProcessor(SimpleSpanProcessor.create(exporter));
        }
        try (var provider = builder.build()) {
            run(provider.get("wiki.trace"), detached);
            var spans = memory.getFinishedSpanItems();
            var root = spans.stream().filter(s -> s.getName().equals("agent.run"))
                            .findFirst().orElseThrow();
            long linked = spans.stream().filter(s -> root.getTraceId().equals(s.getTraceId())
                && root.getSpanId().equals(s.getParentSpanId())).count();
            long errors = spans.stream().filter(s -> s.getStatus().getStatusCode()
                == StatusCode.ERROR).count();
            System.out.printf("trace=%s spans=%d linked=%d errors=%d root=%s%n",
                root.getTraceId(), spans.size(), linked, errors, root.getStatus().getStatusCode());
            if (spans.size() != 3 || linked != (detached ? 0 : 2) || errors != 1
                    || root.getStatus().getStatusCode() != StatusCode.OK)
                throw new AssertionError("unexpected local trace");
        }
    }
}
