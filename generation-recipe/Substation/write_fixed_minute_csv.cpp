// Stream a slice of a row-major double matrix as fixed-standard-time minute CSV.
#include <charconv>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

std::string stamp(std::time_t time, const char* format) {
    char result[40];
    if (!std::strftime(result, sizeof(result), format, std::gmtime(&time)))
        throw std::runtime_error("Invalid timestamp");
    return result;
}

int main(int argc, char** argv) {
    try {
        if (argc != 5) throw std::runtime_error("Usage: csv_writer matrix width first_row end_row");
        const auto width = std::stoul(argv[2]), first = std::stoul(argv[3]), end = std::stoul(argv[4]);
        if (!width || end <= first) throw std::runtime_error("Empty CSV selection");
        const std::time_t start = 1420099200;  // 2015-01-01T08:00:00Z
        std::ifstream input(argv[1], std::ios::binary);
        input.seekg(first * width * sizeof(double));
        std::vector<double> values(width);
        std::string line;
        line.reserve(50 + 20 * width);
        for (size_t i=first; i<end; ++i) {
            if (!input.read(reinterpret_cast<char*>(values.data()), width*sizeof(double)))
                throw std::runtime_error("Incomplete input matrix");
            const std::time_t t = start + i * 60;
            line = stamp(t, "%Y-%m-%dT%H:%M:%SZ") + "," + stamp(t - 8*3600, "%Y-%m-%d %H:%M:%S-08:00");
            for (double value : values) {
                if (!std::isfinite(value)) throw std::runtime_error("Nonfinite sample");
                char buffer[64];
                auto result = std::to_chars(buffer, buffer+sizeof(buffer), value, std::chars_format::fixed, 9);
                if (result.ec != std::errc{}) throw std::runtime_error("Numeric conversion failed");
                line.push_back(',');
                line.append(buffer, result.ptr);
            }
            line.push_back('\n');
            if (std::fwrite(line.data(), 1, line.size(), stdout) != line.size())
                throw std::runtime_error("CSV write failed");
        }
        if (std::fflush(stdout)) throw std::runtime_error("CSV flush failed");
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
