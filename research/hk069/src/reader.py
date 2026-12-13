"""Approved column-byte reader derived from the signed date-bounded mechanism."""
import io, struct, hashlib
import pyarrow as pa
import pyarrow.parquet as pq
class DateBoundedParquet(io.RawIOBase):
    """Expose metadata and only explicitly authorized column byte ranges."""
    def __init__(self, path):
        super().__init__()
        self.handle = path.open("rb", buffering=0)
        self.length = path.stat().st_size
        self.handle.seek(self.length - 8)
        footer_size, magic = struct.unpack("<I4s", self.handle.read(8))
        assert magic == b"PAR1"
        self.footer = self.length - 8 - footer_size
        assert self.footer >= 4
        self.position = 0
        self.ranges = [(0, 4), (self.footer, self.length)]
        self.payload_read_bytes = 0
        self.footer_read_bytes = 8
        self.metadata_only = True

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        offset = (0, self.position, self.length)[whence] + offset
        if offset < 0:
            raise ValueError("negative seek")
        self.position = offset
        return self.position

    def close(self):
        if hasattr(self, "handle"):
            self.handle.close()
        super().close()

    def enable(self, parquet, groups, columns=None):
        ranges = self.ranges.copy()
        for index in groups:
            group = parquet.metadata.row_group(index)
            for j in range(group.num_columns):
                col = group.column(j)
                if columns is not None and col.path_in_schema not in columns: continue
                start = min(x for x in (col.data_page_offset, col.dictionary_page_offset) if x is not None and x > 0)
                stop = start + col.total_compressed_size
                assert 4 <= start < stop <= self.footer
                ranges.append((start, stop))
        merged = []
        for lo, hi in sorted(ranges):
            if merged and lo <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        self.ranges, self.metadata_only = merged, False

    def read(self, size=-1):
        start = self.position
        stop = self.length if size < 0 else min(start + size, self.length)
        if stop <= start:
            return b""
        result = bytearray(stop - start)
        observed = 0
        for lo, hi in self.ranges:
            begin, end = max(lo, start), min(hi, stop)
            if begin >= end:
                continue
            self.handle.seek(begin)
            chunk = self.handle.read(end - begin)
            assert len(chunk) == end - begin
            result[begin - start:end - start] = chunk
            observed += end - begin
            self.payload_read_bytes += max(0, min(end, self.footer) - max(begin, 4))
            self.footer_read_bytes += max(0, end - max(begin, self.footer))
        if observed < stop - start and not self.metadata_only:
            raise PermissionError("request spans unauthorized Parquet payload bytes")
        self.position = stop
        return bytes(result)


def group_content_hash(group_table):
    output = pa.BufferOutputStream()
    with pa.ipc.new_stream(output, group_table.schema) as writer:
        writer.write_table(group_table)
    return hashlib.sha256(output.getvalue().to_pybytes()).hexdigest()


def projected(path,cols):
    with DateBoundedParquet(path) as stream:
        f=pq.ParquetFile(stream,pre_buffer=False,memory_map=False,buffer_size=0)
        assert stream.payload_read_bytes==0
        assert all(f.schema.names.count(x)==1 for x in cols)
        stream.enable(f,range(f.num_row_groups),cols)
        tab=f.read(columns=cols,use_threads=False,use_pandas_metadata=False)
        assert tab.column_names==cols
        return tab,{'payload':stream.payload_read_bytes,'rows':len(tab),
                    'sha256':group_content_hash(tab.replace_schema_metadata(None))}
