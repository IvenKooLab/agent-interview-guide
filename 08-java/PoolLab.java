import java.util.List;
import java.util.concurrent.*;

public class PoolLab {
    static void await(CountDownLatch latch) {
        try {
            if (!latch.await(5, TimeUnit.SECONDS)) throw new AssertionError("timeout");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError(e);
        }
    }

    public static void main(String[] args) throws Exception {
        var pool = new ThreadPoolExecutor(1, 2, 30, TimeUnit.SECONDS,
                new ArrayBlockingQueue<>(1), new ThreadPoolExecutor.AbortPolicy());
        var order = new CopyOnWriteArrayList<String>();
        var aStarted = new CountDownLatch(1);
        var cStarted = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        try {
            Future<?> a = pool.submit(() -> {
                order.add("A");
                aStarted.countDown();
                await(release);
            });
            await(aStarted);
            Future<?> b = pool.submit(() -> { order.add("B"); });
            Future<?> c = pool.submit(() -> {
                order.add("C");
                cStarted.countDown();
                await(release);
            });
            await(cStarted);
            try {
                pool.execute(() -> order.add("D"));
                throw new AssertionError("expected rejection");
            } catch (RejectedExecutionException expected) {
                System.out.println("rejected=D");
            }
            release.countDown();
            for (var task : List.of(a, b, c)) task.get(5, TimeUnit.SECONDS);
            if (!order.equals(List.of("A", "C", "B"))) throw new AssertionError(order);
            System.out.println("order=" + order);
        } finally {
            release.countDown();
            pool.shutdownNow();
        }
    }
}
