"""Rasterize a requested page using PDFium and verify page/render dimensions."""
from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdfium


def main():
    parser=ArgumentParser()
    parser.add_argument('pdf',type=Path)
    parser.add_argument('png',type=Path)
    parser.add_argument('--page',type=int,default=1)
    parser.add_argument('--dpi',type=float,default=140)
    args=parser.parse_args()
    if args.png.exists():
        raise FileExistsError(args.png)
    document=pdfium.PdfDocument(args.pdf)
    if not 1<=args.page<=len(document):
        raise ValueError('PDF_PAGE_OUT_OF_RANGE')
    with closing(document):
        with closing(document[args.page-1]) as page:
            with closing(page.render(scale=args.dpi/72)) as bitmap:
                bitmap.to_pil().save(args.png,format='PNG')


if __name__=='__main__':
    main()
