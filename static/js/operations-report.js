(() => {
    const source = document.getElementById("operations-data");
    if (!source || typeof Chart !== "function") return;

    const theme = getComputedStyle(document.documentElement);
    const color = token => theme.getPropertyValue(token).trim();
    const chartColors = {
        capacity: color("--chart-capacity"),
        confirmed: color("--primary"),
        checkins: color("--success"),
        occupancy: color("--chart-occupancy"),
        applications: color("--warning")
    };
    Chart.defaults.color = color("--text-secondary");
    Chart.defaults.font.family = color("--font-ui");
    Chart.defaults.borderColor = color("--border");
    const rows = JSON.parse(source.textContent);
    const labels = rows.map(row => row.date.slice(5));
    const values = key => rows.map(row => row[key]);
    const series = (label, key, color) => ({
        label,
        data: values(key),
        backgroundColor: color,
        borderColor: color
    });
    const countAxis = {
        beginAtZero: true,
        ticks: { precision: 0 }
    };
    const options = {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false }
    };

    new Chart(document.getElementById("shuttle-chart"), {
        type: "bar",
        data: {
            labels,
            datasets: [
                series("预约容量", "capacity", chartColors.capacity),
                series("确认预约", "confirmed", chartColors.confirmed),
                series("现场签到", "checkins", chartColors.checkins),
                {
                    ...series("上座率", "occupancy", chartColors.occupancy),
                    type: "line",
                    yAxisID: "percentage",
                    order: -1
                }
            ]
        },
        options: {
            ...options,
            scales: {
                y: countAxis,
                percentage: {
                    min: 0,
                    max: 100,
                    position: "right",
                    grid: { drawOnChartArea: false },
                    ticks: { callback: value => value + "%" }
                }
            },
            plugins: {
                tooltip: {
                    callbacks: {
                        label: item => item.dataset.yAxisID === "percentage"
                            ? "上座率 " + item.parsed.y + "%"
                            : item.dataset.label + " " + item.parsed.y
                    }
                }
            }
        }
    });

    new Chart(document.getElementById("carpool-chart"), {
        type: rows.length === 1 ? "bar" : "line",
        data: {
            labels,
            datasets: [
                series("发布行程", "carpool_trips", chartColors.occupancy),
                { ...series("收到申请", "carpool_applications", chartColors.applications), borderDash: [5, 4], order: -1 },
                series("确认乘客", "carpool_confirmed", chartColors.confirmed)
            ]
        },
        options: { ...options, scales: { y: countAxis } }
    });
})();
